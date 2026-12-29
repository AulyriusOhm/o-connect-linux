#!/usr/bin/env python3
"""Auto-test isolé du système de mise à jour O+ Connect.

Tout est confiné dans des dossiers temporaires : HOME/XDG/état/cache factices,
faux binaires `notify-send` et `pkexec` (jamais les vrais), serveur HTTP local
éphémère sur 127.0.0.1:0, manifestes `file://` ou chemins locaux, dry-run.
Aucun accès réseau externe, aucun /etc ni /opt réel, aucun apt/dnf/zypper réel.
"""

from __future__ import annotations

import functools
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import shlex
import subprocess
import sys
import tempfile
import threading
import traceback
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UPDATER = ROOT / "scripts" / "oconnect-update"
PUBLISHER = ROOT / "packaging" / "publish-gitea.sh"


def load_module():
    loader = importlib.machinery.SourceFileLoader("oconnect_update_mod", str(UPDATER))
    spec = importlib.util.spec_from_loader("oconnect_update_mod", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


MOD = load_module()


class Harness:
    def __init__(self):
        self.count = 0
        self.failures = []

    def check(self, condition, label):
        self.count += 1
        if condition:
            print(f"  ok  {self.count:03d} — {label}")
            return True
        print(f"  FAIL {self.count:03d} — {label}")
        self.failures.append(label)
        return False

    def eq(self, actual, expected, label):
        suffix = "" if actual == expected else f" [attendu {expected!r}, obtenu {actual!r}]"
        return self.check(actual == expected, f"{label}{suffix}")

    def contains(self, text, needle, label):
        return self.check(needle in text, f"{label} [recherche {needle!r}]")


H = Harness()


class Sandbox:
    def __init__(self, root: Path, pkexec_exit: int = 42):
        self.root = root
        self.home = root / "home"
        self.config_dir = root / "config"
        self.state = root / "state"
        self.cache = root / "cache"
        self.dist = root / "dist"
        self.fakebin = root / "fakebin"
        for directory in (self.home, self.config_dir, self.dist, self.fakebin):
            directory.mkdir(parents=True, exist_ok=True)
        self.notify_log = root / "notify.log"
        self.pkexec_log = root / "pkexec.log"
        self.config_file = self.config_dir / "update.conf"
        self._write_fakes(pkexec_exit)

    def _write_fakes(self, pkexec_exit):
        notify = self.fakebin / "notify-send"
        notify.write_text(
            "#!/bin/sh\nprintf '%s\\n' \"$*\" >> " + shlex.quote(str(self.notify_log)) + "\nexit 0\n",
            encoding="utf-8",
        )
        notify.chmod(0o755)
        pkexec = self.fakebin / "pkexec"
        pkexec.write_text(
            "#!/bin/sh\n"
            "printf '%s\\n' \"$*\" >> " + shlex.quote(str(self.pkexec_log)) + "\n"
            "printf 'faux pkexec invoque\\n' >&2\n"
            f"exit {pkexec_exit}\n",
            encoding="utf-8",
        )
        pkexec.chmod(0o755)

    def write_config(self, url="", token=None, notify=None):
        lines = ["# fichier de configuration de test"]
        lines.append(f"UPDATE_URL={url}")
        if token is not None:
            lines.append(f"UPDATE_TOKEN={token}")
        if notify is not None:
            lines.append(f"UPDATE_NOTIFY={notify}")
        self.config_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return self.config_file

    def env(self, extra=None):
        path = str(self.fakebin) + os.pathsep + os.environ.get("PATH", "/usr/bin:/bin")
        env = {
            "PATH": path,
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "XDG_STATE_HOME": str(self.home / ".local" / "state"),
            "XDG_CACHE_HOME": str(self.home / ".cache"),
            "LC_ALL": "C.UTF-8",
            "LANG": "C.UTF-8",
            "OC_UPDATE_STATE_DIR": str(self.state),
            "OC_UPDATE_CACHE_DIR": str(self.cache),
            "OC_UPDATE_TIMEOUT": "5",
            "OC_UPDATE_VERSION": "16.0.33-1",
            "OC_UPDATE_DISTRO": "debian",
            "OC_UPDATE_DRY_RUN": "1",
        }
        if self.config_file.exists():
            env["OC_UPDATE_CONFIG"] = str(self.config_file)
        if extra:
            for key, value in extra.items():
                if value is None:
                    env.pop(key, None)
                else:
                    env[key] = str(value)
        return env


def run_cli(args, env, timeout=60):
    return subprocess.run(
        [sys.executable, str(UPDATER)] + list(args),
        env=env,
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
    )


def log_lines(path: Path):
    if not path.exists():
        return []
    return [line for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def notify_lines(sb: Sandbox):
    return log_lines(sb.notify_log)


def pkexec_lines(sb: Sandbox):
    return log_lines(sb.pkexec_log)


def read_state(sb: Sandbox):
    path = sb.state / "update-state.json"
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def cache_files(sb: Sandbox):
    if not sb.cache.exists():
        return []
    return sorted(p.name for p in sb.cache.iterdir())


def make_packages(sb: Sandbox, version="16.0.34-1"):
    deb_name = f"oconnect_{version}_amd64.deb"
    rpm_name = f"oconnect-{version}-1.x86_64.rpm"
    deb_bytes = f"faux-paquet-deb-{version}".encode()
    rpm_bytes = f"faux-paquet-rpm-{version}".encode()
    deb_path = sb.dist / deb_name
    rpm_path = sb.dist / rpm_name
    deb_path.write_bytes(deb_bytes)
    rpm_path.write_bytes(rpm_bytes)
    return {
        "deb_name": deb_name,
        "deb_path": deb_path,
        "deb_sha": hashlib.sha256(deb_bytes).hexdigest(),
        "deb_size": len(deb_bytes),
        "rpm_name": rpm_name,
        "rpm_path": rpm_path,
        "rpm_sha": hashlib.sha256(rpm_bytes).hexdigest(),
        "rpm_size": len(rpm_bytes),
    }


def manifest_for(
    pkgs,
    version="16.0.34-1",
    url_prefix="",
    notes="Correctifs de stabilité et miroir",
    published="2026-12-19T12:00:00Z",
    schema=1,
    packages=None,
):
    if packages is None:
        packages = {
            "deb": {
                "url": url_prefix + pkgs["deb_name"],
                "sha256": pkgs["deb_sha"],
                "size": pkgs["deb_size"],
            },
            "rpm": {
                "url": url_prefix + pkgs["rpm_name"],
                "sha256": pkgs["rpm_sha"],
                "size": pkgs["rpm_size"],
            },
        }
    return {
        "schema": schema,
        "version": version,
        "published": published,
        "notes": notes,
        "packages": packages,
    }


def write_manifest(sb: Sandbox, manifest, name="update.json"):
    path = sb.dist / name
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def write_raw_manifest(sb: Sandbox, text, name="update.json"):
    path = sb.dist / name
    path.write_text(text, encoding="utf-8")
    return path


class RecordingHandler(SimpleHTTPRequestHandler):
    def _record(self):
        self.server.requests.append(
            {
                "method": self.command,
                "path": self.path,
                "authorization": self.headers.get("Authorization"),
            }
        )

    def _require_auth(self):
        if getattr(self.server, "require_auth", False) and not self.headers.get("Authorization"):
            self.send_response(403)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return False
        return True

    def do_GET(self):
        self._record()
        if not self._require_auth():
            return
        super().do_GET()

    def do_HEAD(self):
        self._record()
        if not self._require_auth():
            return
        super().do_HEAD()

    def log_message(self, fmt, *args):
        pass


class LocalServer:
    def __init__(self, directory: Path):
        self.requests = []
        handler = functools.partial(RecordingHandler, directory=str(directory))
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.httpd.requests = self.requests
        self.httpd.require_auth = False
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def start(self):
        self.thread.start()
        return self

    @property
    def base(self):
        host, port = self.httpd.server_address[:2]
        return f"http://{host}:{port}"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def test_versions(_sb):
    pv = MOD.parse_version
    cmp = MOD.compare_versions
    H.eq(pv("16.0.33-1"), ([16, 0, 33], 1), "parse_version 16.0.33-1")
    H.eq(pv("v16.0.34"), ([16, 0, 34], 0), "parse_version préfixe v, release absente = 0")
    H.eq(pv("16.0.33-0"), ([16, 0, 33], 0), "parse_version release 0")
    H.eq(pv("V16.0.33-2"), ([16, 0, 33], 2), "parse_version préfixe V majuscule")
    H.check(cmp("16.0.34-1", "16.0.33-1") > 0, "comparaison 16.0.34-1 > 16.0.33-1")
    H.check(cmp("16.0.33-1", "16.0.34-1") < 0, "comparaison 16.0.33-1 < 16.0.34-1")
    H.eq(cmp("16.0.33-1", "16.0.33-1"), 0, "comparaison égalité")
    H.check(cmp("16.0.33-2", "16.0.33-1") > 0, "comparaison release 2 > 1")
    H.check(cmp("16.0.33-1", "16.0.33-2") < 0, "comparaison release 1 < 2")
    H.check(cmp("v16.0.34-1", "16.0.33-1") > 0, "comparaison préfixe v")
    H.eq(cmp("16.0.33", "16.0.33-0"), 0, "comparaison release absente == -0")
    H.check(cmp("16.1", "16.0.33") > 0, "comparaison 16.1 > 16.0.33 (complétion par zéros)")
    H.check(MOD.is_newer("16.0.33", "16.0.33-1") is False, "is_newer(16.0.33, 16.0.33-1) faux")
    H.check(MOD.is_newer("16.0.34-1", "16.0.33-1") is True, "is_newer(16.0.34-1, 16.0.33-1) vrai")
    for bad in ("abc", "16.x.1", "16.0.33-", "16.0.33-x", ""):
        raised = False
        try:
            pv(bad)
        except MOD.UpdateError:
            raised = True
        H.check(raised, f"parse_version rejette {bad!r}")


def test_distro(sb):
    mapping = {
        "ID=debian\n": "debian",
        'ID=ubuntu\nID_LIKE="debian"\n': "debian",
        'ID=linuxmint\nID_LIKE="ubuntu debian"\n': "debian",
        'ID=pop\nID_LIKE="ubuntu debian"\n': "debian",
        "ID=fedora\n": "fedora",
        'ID="rhel"\nID_LIKE="fedora"\n': "fedora",
        "ID=centos\n": "fedora",
        "ID=rocky\n": "fedora",
        "ID=almalinux\n": "fedora",
        'ID="opensuse-leap"\nID_LIKE="suse opensuse"\n': "suse",
        "ID=sles\n": "suse",
        "ID=opensuse\n": "suse",
        'ID=macustom\nID_LIKE="debian"\n': "debian",
    }
    for text, expected in mapping.items():
        H.eq(
            MOD.detect_distro_from_text(text),
            expected,
            f"distro {expected} depuis {text.strip().splitlines()[0]}",
        )
    H.eq(MOD.detect_distro(override="fedora"), "fedora", "detect_distro : override fedora")
    H.eq(MOD.detect_distro(override="SUSE"), "suse", "detect_distro : override SUSE (casse)")
    raised = False
    try:
        MOD.detect_distro(override="gentoo")
    except MOD.UpdateError:
        raised = True
    H.check(raised, "detect_distro : override invalide rejeté")
    for bad in ("ID=gentoo\n", 'ID="arch"\n'):
        raised = False
        try:
            MOD.detect_distro_from_text(bad)
        except MOD.UpdateError:
            raised = True
        H.check(raised, f"distro inconnue rejetée : {bad.strip()!r}")
    os_release = sb.root / "os-release"
    os_release.write_text("ID=ubuntu\nID_LIKE=debian\n", encoding="utf-8")
    H.eq(
        MOD.detect_distro(os_release_path=str(os_release)),
        "debian",
        "detect_distro lit le fichier os-release",
    )


def test_urls(_sb):
    r = MOD.resolve_url
    H.eq(
        r("https://host/releases/latest/update.json", "oconnect.deb"),
        "https://host/releases/latest/oconnect.deb",
        "urljoin http relatif",
    )
    H.eq(
        r("https://host/releases/latest/update.json", "pkg/oconnect.deb"),
        "https://host/releases/latest/pkg/oconnect.deb",
        "urljoin http sous-dossier",
    )
    H.eq(
        r("file:///tmp/dist/update.json", "oconnect.deb"),
        "file:///tmp/dist/oconnect.deb",
        "urljoin file:// relatif",
    )
    H.eq(r("/tmp/dist/update.json", "oconnect.deb"), "/tmp/dist/oconnect.deb", "chemin local relatif")
    H.eq(
        r("/tmp/dist/update.json", "sub/oconnect.deb"),
        "/tmp/dist/sub/oconnect.deb",
        "chemin local sous-dossier",
    )
    H.eq(
        r("https://host/update.json", "https://cdn.example/oconnect.deb"),
        "https://cdn.example/oconnect.deb",
        "URL absolue conservée",
    )
    H.eq(r("/tmp/dist/update.json", "/abs/oconnect.deb"), "/abs/oconnect.deb", "référence absolue locale")
    raised = False
    try:
        r("https://host/update.json", "ftp://host/x")
    except MOD.UpdateError:
        raised = True
    H.check(raised, "schéma ftp rejeté")
    raised = False
    try:
        r("https://host/update.json", "http://evil.example/oconnect.deb")
    except MOD.UpdateError:
        raised = True
    H.check(raised, "URL de paquet http:// non locale rejetée (MITM)")
    H.eq(r("https://host/update.json", "http://127.0.0.1:8080/oconnect.deb"),
         "http://127.0.0.1:8080/oconnect.deb", "URL de paquet http:// boucle locale acceptée")
    raised = False
    try:
        MOD.check_source_supported("http://updates.example/update.json")
    except MOD.UpdateError:
        raised = True
    H.check(raised, "manifeste http:// non local refusé")
    MOD.check_source_supported("http://localhost/update.json")
    MOD.check_source_supported("https://updates.example/update.json")
    saved = os.environ.get("OC_UPDATE_ALLOW_HTTP")
    try:
        os.environ["OC_UPDATE_ALLOW_HTTP"] = "1"
        MOD.check_source_supported("http://updates.example/update.json")
    finally:
        if saved is None:
            os.environ.pop("OC_UPDATE_ALLOW_HTTP", None)
        else:
            os.environ["OC_UPDATE_ALLOW_HTTP"] = saved
    H.eq(
        MOD.package_filename("https://host/path/oconnect_16.0.34-1_amd64.deb?token=x"),
        "oconnect_16.0.34-1_amd64.deb",
        "package_filename : URL http avec query",
    )
    H.eq(
        MOD.package_filename("file:///tmp/a%20b/oconnect-1.rpm"),
        "oconnect-1.rpm",
        "package_filename : URL file:// avec %20",
    )
    H.eq(
        MOD.package_filename("/tmp/dist/oconnect.deb"),
        "oconnect.deb",
        "package_filename : chemin local",
    )


def test_config_unit(sb):
    etc = sb.root / "etc-update.conf"
    etc.write_text("UPDATE_URL=file:///etc/dist/update.json\nUPDATE_NOTIFY=0\n", encoding="utf-8")
    user = sb.home / ".config" / "oconnect" / "update.conf"
    user.parent.mkdir(parents=True, exist_ok=True)
    user.write_text(
        'UPDATE_URL="file:///home/dist/update.json"\n'
        "UPDATE_TOKEN=jeton-utilisateur\n"
        "UPDATE_NOTIFY=1\n",
        encoding="utf-8",
    )
    override = sb.root / "override.conf"
    override.write_text(
        "UPDATE_URL=file:///override/update.json\n# commentaire\nUPDATE_TOKEN='jeton-override'\n",
        encoding="utf-8",
    )
    env = {
        "HOME": str(sb.home),
        "XDG_CONFIG_HOME": str(sb.home / ".config"),
        "XDG_STATE_HOME": str(sb.home / ".local" / "state"),
        "OC_UPDATE_STATE_DIR": str(sb.state),
        "OC_UPDATE_CACHE_DIR": str(sb.cache),
    }
    cfg = MOD.load_config(env=env, etc_config_path=str(etc))
    H.eq(cfg["url"], "file:///home/dist/update.json", "config utilisateur > /etc (URL)")
    H.eq(cfg["token"], "jeton-utilisateur", "config utilisateur : token (guillemets retirés)")
    H.eq(cfg["notify"], True, "config utilisateur : notify")
    H.eq(cfg["state_dir"], str(sb.state), "config : OC_UPDATE_STATE_DIR respecté")
    H.eq(cfg["cache_dir"], str(sb.cache), "config : OC_UPDATE_CACHE_DIR respecté")

    cfg_over = MOD.load_config(
        env={**env, "OC_UPDATE_CONFIG": str(override)}, etc_config_path=str(etc)
    )
    H.eq(cfg_over["url"], "file:///override/update.json", "OC_UPDATE_CONFIG > config utilisateur (URL)")
    H.eq(cfg_over["token"], "jeton-override", "OC_UPDATE_CONFIG : token (guillemets simples)")
    H.eq(cfg_over["notify"], True, "héritage : notify de la config utilisateur")

    env2 = {
        **env,
        "OC_UPDATE_CONFIG": str(override),
        "OC_UPDATE_URL": "",
        "OC_UPDATE_TOKEN": "jeton-env",
        "OC_UPDATE_NOTIFY": "0",
    }
    cfg2 = MOD.load_config(env=env2, etc_config_path=str(etc))
    H.eq(cfg2["url"], "", "env > OC_UPDATE_CONFIG : URL vide")
    H.eq(cfg2["token"], "jeton-env", "env > OC_UPDATE_CONFIG : token")
    H.eq(cfg2["notify"], False, "env > OC_UPDATE_CONFIG : notify=0")

    user.unlink()
    cfg3 = MOD.load_config(env=env, etc_config_path=str(etc))
    H.eq(cfg3["url"], "file:///etc/dist/update.json", "config /etc utilisée sans config utilisateur")
    H.eq(cfg3["notify"], False, "config /etc : notify=0")

    conf2 = sb.root / "conf2.conf"
    conf2.write_text(
        '  UPDATE_URL = "file:///x.json" \nUPDATE_TOKEN=\n# c\nligne-sans-egal\n',
        encoding="utf-8",
    )
    parsed = MOD.parse_conf_file(str(conf2))
    H.eq(parsed.get("UPDATE_URL"), "file:///x.json", "parse_conf_file : espaces, guillemets, commentaires")
    H.eq(parsed.get("UPDATE_TOKEN"), "", "parse_conf_file : valeur vide")
    H.check("ligne-sans-egal" not in parsed, "parse_conf_file : ligne malformée ignorée")

    raised = False
    try:
        MOD.load_config(env={**env, "OC_UPDATE_CONFIG": str(sb.root / "absent.conf")})
    except MOD.UpdateError:
        raised = True
    H.check(raised, "OC_UPDATE_CONFIG inexistant → erreur")
    for name, value, label in (
        ("OC_UPDATE_TIMEOUT", "abc", "OC_UPDATE_TIMEOUT invalide"),
        ("OC_UPDATE_TIMEOUT", "0", "OC_UPDATE_TIMEOUT nul"),
        ("OC_UPDATE_DISTRO", "gentoo", "OC_UPDATE_DISTRO invalide"),
        ("OC_UPDATE_NOTIFY", "peut-être", "OC_UPDATE_NOTIFY invalide"),
        ("OC_UPDATE_DRY_RUN", "peut-être", "OC_UPDATE_DRY_RUN invalide"),
    ):
        raised = False
        try:
            MOD.load_config(env={**env, name: value})
        except MOD.UpdateError:
            raised = True
        H.check(raised, f"{label} → erreur")

    version_file = sb.root / "VERSION"
    version_file.write_text("16.0.33-1\n", encoding="utf-8")
    H.eq(
        MOD.installed_version(env={}, version_file_path=str(version_file)),
        "16.0.33-1",
        "version installée lue depuis VERSION",
    )
    H.eq(
        MOD.installed_version(
            env={"OC_UPDATE_VERSION": "9.9.9-2"}, version_file_path=str(version_file)
        ),
        "9.9.9-2",
        "OC_UPDATE_VERSION prioritaire sur VERSION",
    )


def test_manifest_unit(_sb):
    base_packages = {
        "deb": {"url": "a.deb", "sha256": "a" * 64, "size": 1},
        "rpm": {"url": "b.rpm", "sha256": "b" * 64, "size": 2},
    }

    def m(**kwargs):
        data = {
            "schema": 1,
            "version": "16.0.34-1",
            "published": "2026-12-19T12:00:00Z",
            "notes": "notes",
            "packages": base_packages,
        }
        data.update(kwargs)
        return data

    ok = MOD.validate_manifest(m(), "debian")
    H.eq(ok["version"], "16.0.34-1", "validate_manifest valide : version")
    H.eq(ok["package"]["format"], "deb", "validate_manifest : paquet deb pour debian")
    H.eq(MOD.validate_manifest(m(), "fedora")["package"]["format"], "rpm", "validate_manifest : paquet rpm pour fedora")
    H.eq(MOD.validate_manifest(m(), "suse")["package"]["format"], "rpm", "validate_manifest : paquet rpm pour suse")
    H.eq(MOD.validate_manifest(m(), "debian")["notes"], "notes", "validate_manifest : notes")

    cases = [
        (m(schema=2), "debian", "schema 2 rejeté"),
        (m(schema="1"), "debian", "schema chaîne rejeté"),
        (m(version=""), "debian", "version vide rejetée"),
        (m(version="abc"), "debian", "version non numérique rejetée"),
        (m(packages={"deb": {"url": "a", "sha256": "b"}}), "fedora", "paquet rpm absent rejeté"),
        (m(packages={"deb": {"url": "", "sha256": "b"}}), "debian", "url vide rejetée"),
        (m(packages={"deb": {"url": "a"}}), "debian", "sha256 absent rejeté"),
        (m(packages={"deb": {"url": "a", "sha256": " "}}), "debian", "sha256 vide rejeté"),
        (m(packages={"deb": {"url": "a", "sha256": "b", "size": "12"}}), "debian", "size chaîne rejetée"),
        (m(packages={"deb": {"url": "a", "sha256": "b", "size": -1}}), "debian", "size négative rejetée"),
        (m(packages=None), "debian", "packages absent rejeté"),
        ([], "debian", "manifeste non objet rejeté"),
    ]
    for data, distro, label in cases:
        raised = False
        try:
            MOD.validate_manifest(data, distro)
        except MOD.UpdateError:
            raised = True
        H.check(raised, f"validate_manifest : {label}")

    H.eq(MOD.short_notes("a" * 300)[-1], "…", "short_notes tronqué avec ellipse")
    H.eq(len(MOD.short_notes("a" * 300)), 120, "short_notes longueur max 120")
    H.eq(MOD.short_notes("  un   deux \n trois "), "un deux trois", "short_notes normalise les espaces")


def test_cli_help_version(sb):
    env = sb.env()
    r = run_cli(["--help"], env)
    H.eq(r.returncode, 0, "--help : code 0")
    for word in ("check", "install", "status", "--version"):
        H.contains(r.stdout, word, f"--help mentionne {word}")
    r_check_help = run_cli(["check", "--help"], env)
    H.eq(r_check_help.returncode, 0, "check --help : code 0")
    H.contains(r_check_help.stdout, "--quiet", "check --help mentionne --quiet")
    r = run_cli(["--version"], env)
    H.eq(r.returncode, 0, "--version : code 0")
    H.contains(r.stdout, "oconnect-update ", "--version affiche le nom de l'outil")
    r = run_cli(["inconnue"], env)
    H.check(r.returncode != 0, "commande inconnue : code non nul")


def test_unconfigured(sb):
    sb.write_config(url="")
    env = sb.env()
    r = run_cli(["check"], env)
    H.eq(r.returncode, 0, "check non configuré : code 0")
    H.contains(r.stdout.lower(), "non configurées", "check non configuré : message")
    r = run_cli(["check", "--quiet"], env)
    H.eq(r.returncode, 0, "check --quiet non configuré : code 0")
    H.eq(r.stdout, "", "check --quiet non configuré : silencieux")
    r = run_cli(["install"], env)
    H.eq(r.returncode, 0, "install non configuré : code 0")
    H.contains(r.stdout.lower(), "non configurées", "install non configuré : message")
    H.check(pkexec_lines(sb) == [], "install non configuré : pkexec non lancé")
    H.check(notify_lines(sb) == [], "install non configuré : aucune notification")

    pkgs = make_packages(sb)
    mpath = write_manifest(sb, manifest_for(pkgs))
    sb.write_config(url="file://" + str(mpath))
    r = run_cli(["check"], sb.env({"OC_UPDATE_URL": ""}))
    H.eq(r.returncode, 0, "OC_UPDATE_URL vide prime sur la config : code 0")
    H.contains(r.stdout.lower(), "non configurées", "OC_UPDATE_URL vide prime sur la config : message")


def test_file_check_available(sb):
    pkgs = make_packages(sb, "16.0.34-1")
    manifest = manifest_for(pkgs, version="16.0.34-1", notes="Correctifs de stabilité et miroir")
    mpath = write_manifest(sb, manifest)
    sb.write_config(url="file://" + str(mpath), notify="1")
    env = sb.env()
    r = run_cli(["check"], env)
    H.eq(r.returncode, 0, "check file:// disponible : code 0")
    H.contains(r.stdout, "Mise à jour 16.0.34-1 disponible", "check : message disponible")
    H.contains(r.stdout, "16.0.33-1", "check : version installée rappelée")
    state = read_state(sb)
    H.check(state is not None, "check : update-state.json écrit")
    state = state or {}
    H.eq(state.get("current"), "16.0.33-1", "état : current")
    H.eq(state.get("latest"), "16.0.34-1", "état : latest")
    H.eq(state.get("available"), True, "état : available true")
    H.eq(state.get("notes"), "Correctifs de stabilité et miroir", "état : notes")
    H.check(
        isinstance(state.get("checked_at"), str) and state["checked_at"].endswith("Z"),
        "état : checked_at ISO UTC",
    )
    pkg_info = state.get("package") or {}
    H.eq(pkg_info.get("sha256"), pkgs["deb_sha"], "état : sha256 du paquet")
    H.eq(pkg_info.get("size"), pkgs["deb_size"], "état : taille du paquet")
    H.eq(pkg_info.get("url"), "file://" + str(pkgs["deb_path"]), "état : URL résolue")
    H.eq(pkg_info.get("filename"), pkgs["deb_name"], "état : nom de fichier")
    notes = notify_lines(sb)
    H.eq(len(notes), 1, "check disponible : 1 notification")
    if notes:
        H.contains(notes[0], "-a O+ Connect", "notify : application O+ Connect")
        H.contains(notes[0], "Mise à jour disponible", "notify : titre")
        H.contains(notes[0], "Version 16.0.34-1", "notify : version")
        H.contains(notes[0], "Correctifs de stabilité", "notify : notes courtes")
    log_text = (sb.state / "update.log").read_text(encoding="utf-8")
    H.contains(log_text, "disponible=True", "journal : résultat du check")

    r = run_cli(["install"], env)
    H.eq(r.returncode, 0, "install dry-run : code 0")
    expected_path = sb.cache / pkgs["deb_name"]
    expected_cmd = "DRY-RUN install: " + shlex.join(
        MOD.install_argv("debian", str(expected_path), pkgs["deb_sha"]))
    H.contains(r.stdout, expected_cmd,
               "install dry-run : pkexec sh -c (copie root + sha256sum -c + apt-get) attendu")
    H.check(expected_path.is_file(), "install dry-run : paquet téléchargé dans le cache")
    H.eq(
        hashlib.sha256(expected_path.read_bytes()).hexdigest(),
        pkgs["deb_sha"],
        "install dry-run : sha256 du paquet en cache",
    )
    H.check(pkexec_lines(sb) == [], "install dry-run : pkexec JAMAIS exécuté")
    H.eq(len(notify_lines(sb)), 1, "install dry-run : pas de notification supplémentaire")
    # deuxième install : paquet déjà en cache et vérifié, pas de nouvel échec
    r2 = run_cli(["install"], env)
    H.eq(r2.returncode, 0, "install dry-run (cache déjà présent) : code 0")
    H.contains(r2.stdout, expected_cmd, "install dry-run (cache) : commande identique")
    log_text = (sb.state / "update.log").read_text(encoding="utf-8")
    H.contains(log_text, "déjà en cache", "journal : réutilisation du cache")


def test_quiet_and_up_to_date(sb):
    pkgs_same = make_packages(sb, "16.0.33-1")
    mpath = write_manifest(sb, manifest_for(pkgs_same, version="16.0.33-1", notes=""))
    sb.write_config(url="file://" + str(mpath))
    r = run_cli(["check"], sb.env())
    H.eq(r.returncode, 0, "check à jour : code 0")
    H.contains(r.stdout, "À jour (16.0.33-1)", "check à jour : message")
    state = read_state(sb) or {}
    H.eq(state.get("available"), False, "état à jour : available false")
    H.eq(state.get("current"), "16.0.33-1", "état à jour : current")
    H.eq(state.get("latest"), "16.0.33-1", "état à jour : latest")
    H.check(notify_lines(sb) == [], "check à jour : aucune notification")
    r = run_cli(["check", "--quiet"], sb.env())
    H.eq(r.returncode, 0, "check --quiet à jour : code 0")
    H.eq(r.stdout, "", "check --quiet à jour : stdout vide")
    H.check(notify_lines(sb) == [], "check --quiet à jour : aucune notification")
    r = run_cli(["install"], sb.env())
    H.eq(r.returncode, 0, "install à jour : code 0")
    H.contains(r.stdout, "À jour (16.0.33-1)", "install à jour : message")
    H.check(pkexec_lines(sb) == [], "install à jour : pkexec non lancé")
    H.check(cache_files(sb) == [], "install à jour : aucun téléchargement")
    notes = notify_lines(sb)
    H.check(
        len(notes) == 1 and "Aucune mise à jour disponible" in notes[0],
        "install à jour : notification aucune mise à jour",
    )

    pkgs_new = make_packages(sb, "16.0.34-1")
    mpath = write_manifest(sb, manifest_for(pkgs_new, version="16.0.34-1"))
    sb.write_config(url="file://" + str(mpath))
    r = run_cli(["check", "--quiet"], sb.env())
    H.eq(r.returncode, 0, "check --quiet disponible : code 0")
    H.eq(r.stdout, "", "check --quiet disponible : stdout vide")
    H.eq(r.stderr, "", "check --quiet disponible : stderr vide")
    state = read_state(sb) or {}
    H.eq(state.get("available"), True, "check --quiet : état écrit")
    notes = notify_lines(sb)
    H.check(
        len(notes) == 2 and "Mise à jour disponible" in notes[-1],
        "check --quiet : notification selon config",
    )


def test_http_with_token(sb):
    pkgs = make_packages(sb, "16.0.35-1")
    mpath = write_manifest(sb, manifest_for(pkgs, version="16.0.35-1", notes="Version HTTP"))
    token = "jeton-secret-tres-prive-123456"
    server = LocalServer(sb.dist).start()
    try:
        server.httpd.require_auth = True
        sb.write_config(url=f"{server.base}/{mpath.name}", token=token, notify="1")
        env = sb.env()
        r = run_cli(["check"], env)
        H.eq(r.returncode, 0, "check HTTP avec token : code 0")
        H.contains(r.stdout, "Mise à jour 16.0.35-1 disponible", "check HTTP : message disponible")
        H.check(token not in r.stdout and token not in r.stderr, "check HTTP : token absent de la sortie")
        auths = [req["authorization"] for req in server.requests]
        H.check(len(server.requests) >= 1, "serveur HTTP local : requête de manifeste reçue")
        H.check(
            len(auths) >= 1 and all(a == f"token {token}" for a in auths),
            "serveur HTTP : en-tête Authorization: token reçu",
        )
        state = read_state(sb) or {}
        H.eq(state.get("package", {}).get("url"), f"{server.base}/{pkgs['deb_name']}", "état HTTP : URL relative résolue")

        r = run_cli(["install"], env)
        H.eq(r.returncode, 0, "install HTTP dry-run : code 0")
        expected_cache = sb.cache / pkgs["deb_name"]
        H.contains(
            r.stdout,
            "DRY-RUN install: " + shlex.join(
                MOD.install_argv("debian", str(expected_cache), pkgs["deb_sha"])),
            "install HTTP : commande dry-run attendue",
        )
        H.check(expected_cache.is_file(), "install HTTP : paquet téléchargé")
        H.eq(
            hashlib.sha256(expected_cache.read_bytes()).hexdigest(),
            pkgs["deb_sha"],
            "install HTTP : paquet vérifié",
        )
        auths = [req["authorization"] for req in server.requests]
        H.check(
            len(server.requests) >= 3 and all(a == f"token {token}" for a in auths),
            "serveur HTTP : token envoyé pour le manifeste et le paquet",
        )
        H.check(pkexec_lines(sb) == [], "install HTTP dry-run : pkexec non exécuté")

        log_text = (sb.state / "update.log").read_text(encoding="utf-8")
        state_text = (sb.state / "update-state.json").read_text(encoding="utf-8")
        H.check(token not in log_text, "token absent de update.log")
        H.check(token not in state_text, "token absent de update-state.json")
        H.check(token not in r.stdout and token not in r.stderr, "token absent de stdout/stderr install")

        rs = run_cli(["status"], env)
        H.eq(rs.returncode, 0, "status HTTP : code 0")
        H.check(token not in rs.stdout, "status : token jamais affiché")
        H.contains(rs.stdout, "défini (masqué)", "status : token indiqué masqué")
        H.contains(rs.stdout, server.base, "status : URL affichée")

        server.httpd.require_auth = False
        sb.write_config(url=f"{server.base}/absent/update.json", token=token)
        r404 = run_cli(["check"], sb.env())
        H.eq(r404.returncode, 1, "check HTTP 404 : code 1")
        H.contains(r404.stderr, "404", "check HTTP 404 : message clair")
        H.check(token not in r404.stderr and token not in r404.stdout, "check HTTP 404 : token absent")
    finally:
        server.close()


def test_manifest_errors(sb):
    def reset_dist():
        for child in sb.dist.iterdir():
            if child.is_file():
                child.unlink()

    def expect_check_error(label, needle, extra_env=None, reset=True):
        if reset:
            reset_dist()
        r = run_cli(["check"], sb.env(extra_env))
        H.eq(r.returncode, 1, f"{label} : code 1")
        H.contains(r.stderr, needle, f"{label} : message d'erreur")
        return r

    pkgs = make_packages(sb, "16.0.34-1")
    mpath = write_manifest(sb, manifest_for(pkgs, version="16.0.34-1", schema=2))
    sb.write_config(url="file://" + str(mpath))
    expect_check_error("manifeste schema≠1", "schema", reset=False)
    H.check(read_state(sb) is None, "manifeste schema≠1 : aucun état écrit")

    reset_dist()
    mpath = write_raw_manifest(sb, "{ pas du json")
    sb.write_config(url="file://" + str(mpath))
    expect_check_error("manifeste JSON invalide", "JSON", reset=False)

    reset_dist()
    mpath = write_manifest(sb, manifest_for(pkgs, version=""))
    sb.write_config(url="file://" + str(mpath))
    expect_check_error("manifeste version vide", "version", reset=False)

    reset_dist()
    only_deb = {"deb": {"url": pkgs["deb_name"], "sha256": pkgs["deb_sha"], "size": pkgs["deb_size"]}}
    mpath = write_manifest(sb, manifest_for(pkgs, packages=only_deb))
    sb.write_config(url="file://" + str(mpath))
    expect_check_error(
        "manifeste sans paquet rpm (fedora)",
        "rpm",
        extra_env={"OC_UPDATE_DISTRO": "fedora"},
        reset=False,
    )

    reset_dist()
    sb.write_config(url="file://" + str(sb.root / "absent" / "update.json"))
    expect_check_error("manifeste introuvable (file://)", "impossible de lire", reset=False)

    reset_dist()
    mpath = write_manifest(sb, manifest_for(pkgs))
    sb.write_config(url="mailto:quelquun@example.org")
    expect_check_error("schéma d'URL non pris en charge", "schéma", reset=False)

    mpath = write_manifest(sb, manifest_for(pkgs))
    sb.write_config(url="file://" + str(mpath))
    r = run_cli(["check"], sb.env({"OC_UPDATE_DISTRO": "gentoo"}))
    H.eq(r.returncode, 1, "OC_UPDATE_DISTRO invalide (CLI) : code 1")
    H.contains(r.stderr, "OC_UPDATE_DISTRO", "OC_UPDATE_DISTRO invalide (CLI) : message")


def test_sha256_and_size(sb):
    pkgs = make_packages(sb, "16.0.34-1")
    good_deb = {"url": pkgs["deb_name"], "sha256": pkgs["deb_sha"], "size": pkgs["deb_size"]}
    good_rpm = {"url": pkgs["rpm_name"], "sha256": pkgs["rpm_sha"], "size": pkgs["rpm_size"]}

    bad_sha = {
        "deb": {"url": pkgs["deb_name"], "sha256": "0" * 64, "size": pkgs["deb_size"]},
        "rpm": good_rpm,
    }
    mpath = write_manifest(sb, manifest_for(pkgs, packages=bad_sha))
    sb.write_config(url="file://" + str(mpath))
    r = run_cli(["install"], sb.env())
    H.eq(r.returncode, 1, "sha256 invalide : code 1")
    H.contains(r.stderr, "sha256", "sha256 invalide : message")
    H.check("DRY-RUN install:" not in r.stdout, "sha256 invalide : aucune commande affichée")
    H.check(pkexec_lines(sb) == [], "sha256 invalide : pkexec jamais lancé")
    H.eq(cache_files(sb), [], "sha256 invalide : aucun fichier résiduel dans le cache")

    bad_size = {
        "deb": {"url": pkgs["deb_name"], "sha256": pkgs["deb_sha"], "size": pkgs["deb_size"] + 10},
        "rpm": good_rpm,
    }
    mpath = write_manifest(sb, manifest_for(pkgs, packages=bad_size))
    sb.write_config(url="file://" + str(mpath))
    r = run_cli(["install"], sb.env())
    H.eq(r.returncode, 1, "taille invalide : code 1")
    H.contains(r.stderr, "taille", "taille invalide : message")
    H.check("DRY-RUN install:" not in r.stdout, "taille invalide : aucune commande affichée")
    H.check(pkexec_lines(sb) == [], "taille invalide : pkexec jamais lancé")
    H.eq(cache_files(sb), [], "taille invalide : aucun fichier résiduel dans le cache")

    mpath = write_manifest(sb, manifest_for(pkgs, packages={"deb": good_deb, "rpm": good_rpm}))
    sb.write_config(url="file://" + str(mpath))
    r = run_cli(["install"], sb.env())
    H.eq(r.returncode, 0, "paquet valide après échecs : code 0")
    H.contains(r.stdout, "DRY-RUN install:", "paquet valide : commande affichée")
    H.eq(cache_files(sb), [pkgs["deb_name"]], "paquet valide : seul le paquet vérifié est en cache")


def test_distro_commands(sb):
    pkgs = make_packages(sb, "16.0.34-1")
    mpath = write_manifest(sb, manifest_for(pkgs, version="16.0.34-1"))
    sb.write_config(url="file://" + str(mpath))
    deb_cache = sb.cache / pkgs["deb_name"]
    rpm_cache = sb.cache / pkgs["rpm_name"]
    expectations = [
        ("debian", deb_cache, pkgs["deb_sha"], "apt-get install -y"),
        ("fedora", rpm_cache, pkgs["rpm_sha"], "dnf install -y"),
        ("suse", rpm_cache, pkgs["rpm_sha"],
         "zypper --non-interactive install --force-resolution"),
    ]
    for distro, cache_path, sha, manager in expectations:
        r = run_cli(["install"], sb.env({"OC_UPDATE_DISTRO": distro}))
        H.eq(r.returncode, 0, f"install dry-run distro {distro} : code 0")
        expected = "DRY-RUN install: " + shlex.join(MOD.install_argv(distro, str(cache_path), sha))
        H.contains(r.stdout, expected, f"install dry-run distro {distro} : commande attendue")
        H.contains(r.stdout, manager, f"install dry-run distro {distro} : gestionnaire {distro}")
        H.contains(r.stdout, sha, f"install dry-run distro {distro} : sha256 transmis à pkexec")
        H.check(pkexec_lines(sb) == [], f"install dry-run distro {distro} : pkexec non exécuté")

    os_release = Path("/etc/os-release")
    if os_release.is_file():
        try:
            host_family = MOD.detect_distro_from_text(os_release.read_text(encoding="utf-8", errors="replace"))
        except MOD.UpdateError:
            host_family = None
        if host_family in ("debian", "fedora", "suse"):
            r = run_cli(["install"], sb.env({"OC_UPDATE_DISTRO": None}))
            expected = {
                "debian": "apt-get install -y",
                "fedora": "dnf install -y",
                "suse": "zypper --non-interactive install --force-resolution",
            }[host_family]
            H.eq(r.returncode, 0, f"détection réelle /etc/os-release ({host_family}) : code 0")
            H.contains(r.stdout, expected, f"détection réelle /etc/os-release ({host_family}) : commande")


def test_local_path_manifest(sb):
    pkgs = make_packages(sb, "16.0.34-1")
    mpath = write_manifest(sb, manifest_for(pkgs, version="16.0.34-1"))
    sb.write_config(url=str(mpath))
    r = run_cli(["check"], sb.env())
    H.eq(r.returncode, 0, "check chemin local : code 0")
    H.contains(r.stdout, "Mise à jour 16.0.34-1 disponible", "check chemin local : message")
    state = read_state(sb) or {}
    H.eq(state.get("package", {}).get("url"), str(pkgs["deb_path"]), "état chemin local : URL résolue absolue")
    r = run_cli(["install"], sb.env())
    H.eq(r.returncode, 0, "install chemin local dry-run : code 0")
    H.contains(
        r.stdout,
        "DRY-RUN install: " + shlex.join(
            MOD.install_argv("debian", str(sb.cache / pkgs["deb_name"]), pkgs["deb_sha"])),
        "install chemin local : commande attendue",
    )
    H.check((sb.cache / pkgs["deb_name"]).is_file(), "install chemin local : paquet en cache")


def test_install_real_success(sb):
    pkgs = make_packages(sb, "16.0.34-1")
    mpath = write_manifest(sb, manifest_for(pkgs, version="16.0.34-1"))
    sb.write_config(url="file://" + str(mpath), notify="1")
    r = run_cli(["install"], sb.env({"OC_UPDATE_DRY_RUN": "0"}))
    H.eq(r.returncode, 0, "install réel (faux pkexec code 0) : code 0")
    H.contains(r.stdout, "Mise à jour 16.0.34-1 installée", "install réel : message installé")
    H.contains(r.stdout, "Relancez O+ Connect", "install réel : invite à relancer")
    expected_args = " ".join(MOD.install_argv(
        "debian", str(sb.cache / pkgs["deb_name"]), pkgs["deb_sha"])[1:])
    H.eq(
        [line.strip() for line in pkexec_lines(sb)],
        [expected_args],
        "install réel : arguments transmis à pkexec (sh -c + chemin + nom + sha256)",
    )
    state = read_state(sb) or {}
    H.eq(state.get("current"), "16.0.34-1", "install réel : état current = latest")
    H.eq(state.get("latest"), "16.0.34-1", "install réel : état latest")
    H.eq(state.get("available"), False, "install réel : état available false")
    H.check(isinstance(state.get("installed_at"), str) and state["installed_at"].endswith("Z"), "install réel : état installed_at")
    notes = notify_lines(sb)
    H.check(
        any("Mise à jour installée" in line and "Relancez O+ Connect" in line for line in notes),
        "install réel : notification installée",
    )
    H.check(not (sb.cache / pkgs["deb_name"]).exists(), "install réel : paquet retiré du cache après succès")
    log_text = (sb.state / "update.log").read_text(encoding="utf-8")
    H.contains(log_text, "code retour 0", "install réel : code retour journalisé")


def test_install_real_failure(sb):
    pkgs = make_packages(sb, "16.0.34-1")
    mpath = write_manifest(sb, manifest_for(pkgs, version="16.0.34-1"))
    sb.write_config(url="file://" + str(mpath), notify="1")
    r = run_cli(["install"], sb.env({"OC_UPDATE_DRY_RUN": "0"}))
    H.eq(r.returncode, 1, "install réel (faux pkexec code 1) : code 1")
    H.contains(r.stderr, "Échec", "install réel en échec : message")
    H.check("Mise à jour 16.0.34-1 installée" not in r.stdout, "install réel en échec : pas de message de succès")
    H.check(len(pkexec_lines(sb)) == 1, "install réel en échec : pkexec appelé une fois")
    state = read_state(sb) or {}
    H.eq(state.get("current"), "16.0.33-1", "install réel en échec : current inchangé")
    H.eq(state.get("available"), True, "install réel en échec : available reste vrai")
    H.check("installed_at" not in state, "install réel en échec : pas d'installed_at")
    H.check(
        not any("Mise à jour installée" in line for line in notify_lines(sb)),
        "install réel en échec : pas de notification de succès",
    )
    log_text = (sb.state / "update.log").read_text(encoding="utf-8")
    H.contains(log_text, "code retour 1", "install réel en échec : code retour journalisé")


def test_notify_variants(sb):
    pkgs = make_packages(sb, "16.0.34-1")
    mpath = write_manifest(sb, manifest_for(pkgs, version="16.0.34-1"))
    sb.write_config(url="file://" + str(mpath), notify="0")
    r = run_cli(["check"], sb.env())
    H.eq(r.returncode, 0, "notify désactivé : check code 0")
    H.contains(r.stdout, "Mise à jour 16.0.34-1 disponible", "notify désactivé : message affiché")
    H.check(notify_lines(sb) == [], "UPDATE_NOTIFY=0 : aucune notification")
    H.eq((read_state(sb) or {}).get("available"), True, "notify désactivé : état écrit")

    sb.write_config(url="file://" + str(mpath), notify="1")
    missing = sb.root / "bin-absent" / "notify-send"
    r = run_cli(["check"], sb.env({"OC_UPDATE_NOTIFY_BIN": str(missing)}))
    H.eq(r.returncode, 0, "notify-send absent : check code 0")
    H.eq(notify_lines(sb), [], "notify-send absent : aucune notification")
    log_text = (sb.state / "update.log").read_text(encoding="utf-8")
    H.contains(log_text, "notification impossible", "notify-send absent : journalisé")

    failing = sb.root / "notify-fail"
    failing.write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")
    failing.chmod(0o755)
    r = run_cli(["check"], sb.env({"OC_UPDATE_NOTIFY_BIN": str(failing)}))
    H.eq(r.returncode, 0, "notify-send en échec : check code 0")
    log_text = (sb.state / "update.log").read_text(encoding="utf-8")
    H.contains(log_text, "notification échouée", "notify-send en échec : journalisé")


def test_status(sb):
    r0 = run_cli(["status"], sb.env())
    H.eq(r0.returncode, 0, "status sans config : code 0")
    H.contains(r0.stdout, "aucune vérification enregistrée", "status sans état : message")

    token = "jeton-status-secret-987654"
    pkgs = make_packages(sb, "16.0.34-1")
    mpath = write_manifest(sb, manifest_for(pkgs, version="16.0.34-1", notes="Notes status"))
    sb.write_config(url="file://" + str(mpath), token=token, notify="1")
    r1 = run_cli(["check"], sb.env())
    H.eq(r1.returncode, 0, "check avant status : code 0")
    H.check(token not in r1.stdout and token not in r1.stderr, "check : token jamais affiché")
    rs = run_cli(["status"], sb.env())
    H.eq(rs.returncode, 0, "status : code 0")
    H.contains(rs.stdout, "O+ Connect", "status : titre")
    H.contains(rs.stdout, "file://" + str(mpath), "status : URL de configuration")
    H.contains(rs.stdout, "défini (masqué)", "status : token masqué")
    H.check(token not in rs.stdout, "status : valeur du token absente")
    H.contains(rs.stdout, "Version       : 16.0.33-1", "status : version installée")
    H.contains(rs.stdout, "dernière 16.0.34-1", "status : dernière version connue")
    H.contains(rs.stdout, "mise à jour disponible : oui", "status : disponibilité")
    H.contains(rs.stdout, str(sb.state / "update-state.json"), "status : chemin de l'état")
    H.contains(rs.stdout, str(sb.state / "update.log"), "status : chemin du journal")


def test_config_errors_cli(sb):
    env = sb.env()
    r = run_cli(["check"], {**env, "OC_UPDATE_CONFIG": str(sb.root / "absent.conf")})
    H.eq(r.returncode, 1, "OC_UPDATE_CONFIG absent (CLI) : code 1")
    H.contains(r.stderr, "introuvable", "OC_UPDATE_CONFIG absent (CLI) : message")
    r = run_cli(["check"], sb.env({"OC_UPDATE_TIMEOUT": "abc"}))
    H.eq(r.returncode, 1, "OC_UPDATE_TIMEOUT invalide (CLI) : code 1")
    H.contains(r.stderr, "OC_UPDATE_TIMEOUT", "OC_UPDATE_TIMEOUT invalide (CLI) : message")
    r = run_cli(["check"], sb.env({"OC_UPDATE_NOTIFY": "peut-être"}))
    H.eq(r.returncode, 1, "OC_UPDATE_NOTIFY invalide (CLI) : code 1")
    H.contains(r.stderr, "UPDATE_NOTIFY", "OC_UPDATE_NOTIFY invalide (CLI) : message")
    sb.write_config(url="file://" + str(sb.dist / "update.json"))
    r = run_cli(["check"], sb.env({"OC_UPDATE_VERSION": ""}))
    if MOD._query_package_version():
        H.check(r.returncode in (0, 1),
                "version installée : paquet présent sur cette machine, contrôle neutralisé")
    else:
        H.eq(r.returncode, 1, "version installée introuvable : code 1")
        H.contains(r.stderr, "version installée introuvable", "version installée introuvable : message")


def test_signed_manifest(sb):
    write_manifest(sb, manifest_for(make_packages(sb, "16.0.34-1"), version="16.0.34-1"))
    manifest = sb.dist / "update.json"
    signature = sb.dist / "update.json.asc"
    home = sb.root / "gnupg"
    home.mkdir(mode=0o700)
    env = sb.env({"GNUPGHOME": home, "DIST_DIR": sb.dist})

    def run(*args):
        return subprocess.run(args, env=env, capture_output=True, timeout=30, check=True).stdout

    try:
        run("gpg", "--batch", "--passphrase", "", "--quick-gen-key",
            "Selftest <test@example.invalid>", "ed25519", "sign", "1d")
        listing = run("gpg", "--with-colons", "--list-keys").decode()
        env["UPDATE_SIGN_KEY"] = next(line.split(":")[9] for line in listing.splitlines()
                                      if line.startswith("fpr:"))
        keyring = sb.root / "trusted.gpg"
        keyring.write_bytes(run("gpg", "--export"))
        plan = run("bash", PUBLISHER, "--dry-run")
        H.check(b"name=update.json.asc" in plan and not signature.exists(), "plan de signature sans écriture")
        run("bash", PUBLISHER, "--sign-only")
    finally:
        run("gpgconf", "--kill", "gpg-agent")

    system = sb.root / "system.conf"
    system.write_text(f"UPDATE_KEYRING={keyring}\n")
    sb.config_file.write_text("UPDATE_KEYRING=\n")
    cfg = MOD.load_config(sb.env({"OC_UPDATE_URL": manifest.as_uri(), "OC_UPDATE_KEYRING": ""}), system)
    H.eq(cfg["keyring"], str(keyring), "clé système non neutralisable par l'utilisateur")
    logger = MOD.Logger(sb.root / "signed.log", "")
    H.eq(MOD.fetch_manifest(cfg, "debian", logger)["version"], "16.0.34-1", "signature GPG valide")

    def reject(label):
        try:
            MOD.fetch_manifest(cfg, "debian", logger)
        except MOD.UpdateError:
            H.check(True, label)
        else:
            H.check(False, label)

    data = manifest.read_bytes()
    manifest.write_bytes(data + b" ")
    reject("JSON encore valide mais modifié refusé")
    manifest.write_bytes(data)
    keyring.rename(sb.root / "saved.gpg")
    reject("trousseau manquant refusé")
    (sb.root / "saved.gpg").rename(keyring)
    signature.write_bytes(b"invalid")
    reject("signature corrompue refusée")
    signature.unlink()
    reject("signature absente refusée")


def test_publish_dry_run(sb):
    syntax = subprocess.run(["bash", "-n", str(PUBLISHER)], capture_output=True, text=True)
    H.eq(syntax.returncode, 0, "publish-gitea.sh : bash -n OK")
    pkgs = make_packages(sb, "16.0.34-1")
    write_manifest(sb, manifest_for(pkgs, version="16.0.34-1"))
    (sb.dist / "SHA256SUMS").write_text("somme  update.json\n", encoding="utf-8")
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "DIST_DIR": str(sb.dist),
        "GITEA_URL": "https://gitea.invalid",
        "GITEA_REPO": "Test/repo",
        "TAG": "latest",
    }
    r = subprocess.run(
        ["bash", str(PUBLISHER), "--dry-run"],
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    H.eq(r.returncode, 0, "publish-gitea.sh --dry-run : code 0 (sans jeton)")
    H.contains(r.stdout, "GET    https://gitea.invalid/api/v1/repos/Test/repo/releases/tags/latest", "dry-run : GET release par tag")
    H.contains(r.stdout, "POST https://gitea.invalid/api/v1/repos/Test/repo/releases (création", "dry-run : POST release si absent")
    H.contains(r.stdout, "name=update.json", "dry-run : envoi update.json")
    H.contains(r.stdout, f"name={pkgs['deb_name']}", "dry-run : envoi du paquet deb")
    H.contains(r.stdout, f"name={pkgs['rpm_name']}", "dry-run : envoi du paquet rpm")
    H.contains(r.stdout, "name=SHA256SUMS", "dry-run : envoi SHA256SUMS")
    H.contains(r.stdout, "aucun appel réseau effectué", "dry-run : aucun réseau")
    r_bad = subprocess.run(
        ["bash", str(PUBLISHER), "--dry-run"],
        env={**env, "DIST_DIR": str(sb.root / "absent")},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    H.eq(r_bad.returncode, 1, "publish-gitea.sh sans dist : code 1")
    H.contains(r_bad.stderr, "introuvable", "publish-gitea.sh sans dist : message")


def run_case(name, fn, **sandbox_kwargs):
    print(f"[{name}]")
    with tempfile.TemporaryDirectory(prefix="oc-update-test-") as tmp:
        sb = Sandbox(Path(tmp), **sandbox_kwargs)
        try:
            fn(sb)
        except Exception:
            print(f"  ERREUR interne du test {name} :")
            traceback.print_exc()
            H.check(False, f"test {name} sans exception interne")


def main():
    cases = [
        ("comparaison de versions", test_versions, {}),
        ("détection de distribution", test_distro, {}),
        ("résolution d'URL et noms de fichiers", test_urls, {}),
        ("chargement de configuration (env > OC_UPDATE_CONFIG > user > /etc)", test_config_unit, {}),
        ("validation du manifeste", test_manifest_unit, {}),
        ("CLI --help / --version", test_cli_help_version, {}),
        ("mises à jour non configurées", test_unconfigured, {}),
        ("check file:// disponible + install dry-run", test_file_check_available, {}),
        ("à jour, --quiet et silencieux", test_quiet_and_up_to_date, {}),
        ("HTTP local avec jeton Authorization", test_http_with_token, {}),
        ("manifestes invalides et erreurs", test_manifest_errors, {}),
        ("sha256 et taille invalides", test_sha256_and_size, {}),
        ("distribution debian/fedora/suse (commandes dry-run)", test_distro_commands, {}),
        ("manifeste par chemin local", test_local_path_manifest, {}),
        ("install réel via faux pkexec (succès)", test_install_real_success, {"pkexec_exit": 0}),
        ("install réel via faux pkexec (échec)", test_install_real_failure, {"pkexec_exit": 1}),
        ("notifications : désactivé, absent, échec", test_notify_variants, {}),
        ("commande status", test_status, {}),
        ("erreurs de configuration (CLI)", test_config_errors_cli, {}),
        ("publication Gitea --dry-run", test_publish_dry_run, {}),
        ("signature du manifeste", test_signed_manifest, {}),
    ]
    for name, fn, kwargs in cases:
        run_case(name, fn, **kwargs)
    if H.failures:
        print(
            f"\nSELF-CHECK UPDATE FAILED "
            f"({len(H.failures)} échec(s) sur {H.count} vérifications)"
        )
        for label in H.failures:
            print(f"  - {label}")
        return 1
    print(f"\nSELF-CHECK UPDATE OK ({H.count} vérifications)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
