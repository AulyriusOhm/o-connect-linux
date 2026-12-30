use tracing::{
    Event, Subscriber,
    field::{Field, Visit},
};
use tracing_subscriber::{Layer, layer::Context, prelude::*};

// Only fixed labels leave the helper. Upstream events may contain keys or file names.
fn stage(message: &str) -> Option<&'static str> {
    if message.starts_with("panta[") {
        let (_, text) = message.split_once("]:")?;
        let text = text.trim_start();
        return if text.starts_with("sent oshare win message") {
            Some("Annonce OShare envoyée · attente de connexion TCP")
        } else if text.starts_with("cannot send oshare win message")
            || text.starts_with("failed to encrypt oshare win message")
        {
            Some("Échec de l’annonce OShare")
        } else if text.starts_with("oshare win decode failed") {
            Some("Réponse OShare illisible")
        } else {
            None
        };
    }
    let text = message.strip_prefix("file_share: ")?;
    [
        ("OPPO Share identity received", "Identité OShare reçue"),
        (
            "queued outgoing task=",
            "Envoi préparé · attente de l’annonce OShare",
        ),
        (
            "incoming TCP connect",
            "Connexion TCP reçue · négociation TLS",
        ),
        (
            "rejecting connection",
            "Connexion refusée · adresse non authentifiée",
        ),
        ("TLS accept error", "Échec de la négociation TLS"),
        ("TLS accept timed out", "Délai TLS dépassé"),
        ("HTTP request from phone", "TLS établi · requête HTTP reçue"),
        (
            "server connection error",
            "Échec du dialogue HTTP ou WebSocket",
        ),
        (
            "sent sendRequest",
            "Offre envoyée par WebSocket · attente du téléphone",
        ),
    ]
    .into_iter()
    .find_map(|(prefix, label)| text.starts_with(prefix).then_some(label))
}

struct Diagnostics;
impl Visit for Diagnostics {
    fn record_debug(&mut self, field: &Field, value: &dyn std::fmt::Debug) {
        if field.name() == "message"
            && let Some(label) = stage(&format!("{value:?}"))
        {
            println!("{}", serde_json::json!({"stage":label}));
            eprintln!("OShare · {label}");
        }
    }
}
impl<S: Subscriber> Layer<S> for Diagnostics {
    fn on_event(&self, event: &Event<'_>, _: Context<'_, S>) {
        event.record(&mut Diagnostics);
    }
}
pub fn init() {
    let filter = tracing_subscriber::filter::Targets::new()
        .with_target("oplus_connect_daemon::file_share", tracing::Level::DEBUG)
        .with_target("oplus_connect_daemon::panta", tracing::Level::DEBUG);
    tracing_subscriber::registry()
        .with(Diagnostics.with_filter(filter))
        .init();
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn distinguishes_steps_without_forwarding_payloads() {
        for msg in [
            "panta[peer]: sent oshare win message on session=private",
            "file_share: incoming TCP connect from private",
            "file_share: TLS accept error: private",
            "file_share: HTTP request from phone: GET /private",
        ] {
            assert!(!stage(msg).unwrap().contains("private"));
        }
        assert_eq!(stage("file_share: ← ws private"), None);
        assert_eq!(
            stage("panta[peer]: oshare win tx counter=1 json=private"),
            None
        );
    }
}
