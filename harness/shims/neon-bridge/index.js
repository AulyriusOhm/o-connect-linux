'use strict';

const events = require('./events');
const linux = require('./linux');

const KNOWN_API = [
  'CancelFileDragOut', 'CancleFilePaste', 'CopyFIleDowndloadFinish', 'CreateSystemLocalDrag',
  'DeleteCurrentUserRegistAutoRun', 'DragFileFromMobile', 'DragOutFileDownloadFinish',
  'EnumerateRegistrySubkeys', 'GetSystemFileThumbnail', 'GetSystemInfo', 'GetSystemPowerInfo',
  'QueryServiceStatus', 'ReadRegistry', 'ShellExecuteEx', 'StartCopyFile', 'StartFileDragOut',
  'StartMonitorPackagesRegistry', 'StopMonitorPackagesRegistry', 'WriteRegistry',
  'appNotificationMessage', 'checkLocalNetwork', 'checkProcessesRunning', 'clearAllNotification',
  'connectAgent', 'copyFilesToClipboard', 'copyFilesToCustomClipboard', 'copyLocalFilesToClipboard',
  'createAgent', 'createFileProviderManager', 'createIncallNotification', 'createNotification',
  'createVerificationCodenotification', 'dragLocalRollback', 'dragPeerToLocal',
  'executeWithMacAdminAuthorization', 'fileHighlighting', 'fileManagerAddDragListening',
  'fileManagerImageCorrectFormatter', 'fileManagerRemoveDragListening', 'fileMovement',
  'fileProviderCheckExtensionAuthorization', 'fileProviderManagerSignalEnumerator',
  'fileProviderManagerSignalEnumeratorForFile', 'fileSearch', 'fileSearchGetThumbnails',
  'fileSearchInit', 'fileSearchUnInit', 'filedetails', 'find_processes_by_name', 'getAgentState',
  'getClipboardCopyFilePaths', 'getDesktopWallpaper', 'getOpenAppsByPath', 'getSystemFileThumbnail',
  'getSystemMute', 'getSystemVolume', 'get_volume_free_space', 'hasUnreadNotification', 'initLog',
  'initclipboard', 'installMountedAppWithAdminAuthorization', 'isSupportedWindows',
  'listAudioDevices', 'monitorAudioHardwareChanges', 'notificationDeleteToast',
  'notificationRegisterCallback', 'notificationShowToast', 'notificationSilentShowToast',
  'openAuxiliaryPermissions', 'openFileBySpecificApp', 'openNotificationCenter',
  'openNotificationPerferences', 'oshareCancelFileTask', 'oshareCancelTask', 'oshareConfig',
  'oshareDownload', 'oshareGetThumbnail', 'oshareInitSocket', 'oshareRegisterReceive',
  'oshareSetDebugLog', 'oshareUpload', 'playAudioFile', 'play_mp3', 'reSetAgent',
  'registerAgentCallback', 'registerNetworkPermissionCallback', 'releaseRemoteFileSearchSession',
  'removeSingleNotification', 'removeTrayListener', 'requestNotificationPermission',
  'requestNotificationPermissionRealtime', 'restoreVolumeSnapshot', 'searchBigthumbnails',
  'searchFilesByName', 'searchRecentDirectoris', 'searchRemoteFiles', 'searchRemoteFolders',
  'searchRemoteRecentFiles', 'searchThumbnails', 'sendMsg', 'setClipboardData',
  'setFileTimestamps', 'setPreventSleepMode', 'setProgrammaticDragCallback', 'setSystemMute',
  'setSystemVolume', 'showExtensionSystemSettingsPage', 'startAllTypeDragListen',
  'startClipboardListening', 'startDrag', 'stopAllTypeDragListen', 'stopAudio',
  'stopClipboardListening', 'storeVolumeSnapshot', 'subscribe', 'subscribeCast', 'subscribeEx',
  'subscribeRc', 'subscribeRcUi', 'syncSystemCertificatesForElectronHttps',
  'triggerLocalNetworkPrivacyAlert', 'uploadLoggerFile', 'wakeDisplay', 'wifiInformation',
  'unsubscribe', 'unsubscribeCast', 'unsubscribeEx', 'unsubscribeRc', 'unsubscribeRcUi',
];

function logInternal(line) {
  try {
    process.stderr.write('[neon-bridge] ' + line + '\n');
  } catch (_) {}
}

const seenAccess = new Set();
function logAccess(name) {
  if (seenAccess.has(name)) return;
  seenAccess.add(name);
  try {
    process.stderr.write('BRIDGE_ACCESS ' + name + '\n');
  } catch (_) {}
}

function makeSafeProxy(label) {
  const children = new Map();
  let proxy;
  const target = function () {};
  const handler = {
    get(t, prop) {
      if (prop === 'then') {
        return (onFulfilled) => {
          try {
            const r = typeof onFulfilled === 'function' ? onFulfilled(undefined) : undefined;
            return Promise.resolve(r);
          } catch (err) {
            return Promise.reject(err);
          }
        };
      }
      if (prop === 'catch') return () => Promise.resolve(undefined);
      if (prop === 'finally') {
        return (onFinally) => {
          if (typeof onFinally === 'function') {
            try {
              onFinally();
            } catch (_) {}
          }
          return Promise.resolve(undefined);
        };
      }
      if (prop === 'length') return 0;
      if (prop === 'name') return label;
      if (prop === 'toString') return () => `[neon-bridge fallback ${label}]`;
      if (prop === 'valueOf') return () => 0;
      if (prop === 'toJSON') return () => null;
      if (prop === Symbol.toPrimitive) return (hint) => (hint === 'string' ? '' : 0);
      if (prop === Symbol.iterator) return function* () {};
      if (prop === Symbol.for('nodejs.util.inspect.custom')) {
        return () => `[neon-bridge fallback ${label}]`;
      }
      if (prop === 'constructor' || prop === '__esModule') return undefined;
      if (typeof prop === 'symbol') return undefined;
      const key = String(prop);
      if (!children.has(key)) children.set(key, makeSafeProxy(label + '.' + key));
      return children.get(key);
    },
    apply() {
      return proxy;
    },
    construct() {
      return proxy;
    },
    set() {
      return true;
    },
    has() {
      return true;
    },
    deleteProperty() {
      return true;
    },
  };
  proxy = new Proxy(target, handler);
  return proxy;
}

function guarded(name, fn) {
  return function (...args) {
    let result;
    try {
      result = fn.apply(this, args);
    } catch (err) {
      logInternal(`method ${name} threw: ${(err && err.stack) || err}`);
      return makeSafeProxy(name);
    }
    if (result && typeof result.then === 'function' && typeof result.catch === 'function') {
      try {
        return result.catch((err) => {
          logInternal(`method ${name} rejected: ${(err && err.stack) || err}`);
          return undefined;
        });
      } catch (_) {
        return result;
      }
    }
    return result;
  };
}

const hub = new events.EventHub();
try { linux._setHub(hub); } catch (_) {}
const implemented = new Map();

function put(name, fn) {
  implemented.set(name, guarded(name, fn));
}

put('subscribe', (id, cb) => hub.subscribe('dsp', id, cb));
put('unsubscribe', (id, cb) => hub.unsubscribe('dsp', id, cb));
put('subscribeCast', (id, cb) => hub.subscribe('cast', id, cb));
put('unsubscribeCast', (id, cb) => hub.unsubscribe('cast', id, cb));
put('subscribeEx', (id, cb) => hub.subscribe('ex', id, cb));
put('unsubscribeEx', (id, cb) => hub.unsubscribe('ex', id, cb));
put('subscribeRc', (id, cb) => hub.subscribe('rc', id, cb));
put('unsubscribeRc', (id, cb) => hub.unsubscribe('rc', id, cb));
put('subscribeRcUi', (id, cb) => hub.subscribe('rcui', id, cb));
put('unsubscribeRcUi', (id, cb) => hub.unsubscribe('rcui', id, cb));

for (const [name, fn] of Object.entries(linux.methods)) {
  put(name, fn);
}

const api = {};
for (const name of KNOWN_API) {
  if (!implemented.has(name)) api[name] = makeSafeProxy(name);
}
for (const [name, fn] of implemented) {
  api[name] = fn;
}

const extraCache = new Map();
const INTERNAL = {
  __shutdown() {
    hub.closeAll();
    try { linux.shutdown(); } catch (_) {}
    return true;
  },
  __apiNames() {
    return KNOWN_API.slice();
  },
};

const bridge = new Proxy(api, {
  get(target, prop, receiver) {
    if (prop === 'then') return undefined;
    if (prop === '__esModule') return false;
    if (prop === Symbol.toStringTag) return 'NeonBridgeLinux';
    if (prop === Symbol.for('nodejs.util.inspect.custom')) return () => '[neon-bridge linux shim]';
    if (typeof prop === 'symbol') return undefined;
    if (Object.prototype.hasOwnProperty.call(INTERNAL, prop)) return INTERNAL[prop];
    if (implemented.has(prop)) return target[prop];
    if (Object.prototype.hasOwnProperty.call(target, prop)) {
      if (prop !== 'default') logAccess(prop);
      return target[prop];
    }
    logAccess(prop);
    if (!extraCache.has(prop)) extraCache.set(prop, makeSafeProxy(prop));
    return extraCache.get(prop);
  },
  set(target, prop, value) {
    if (typeof prop === 'string') {
      implemented.set(prop, value);
      target[prop] = value;
    }
    return true;
  },
  has() {
    return true;
  },
});

module.exports = bridge;
