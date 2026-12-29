'use strict';

const { contextBridge, ipcRenderer } = require('electron');

if (process.isMainFrame) {
  contextBridge.exposeInMainWorld('oconnect', {
    lan: () => ipcRenderer.invoke('desktop:lan'),
    preferences: () => ipcRenderer.invoke('desktop:preferences'),
    preference: (key, value) => ipcRenderer.invoke('desktop:preference', key, value),
    services: token => ipcRenderer.invoke('desktop:services', token),
    serviceAction: (token, action) => ipcRenderer.invoke('desktop:serviceAction', token, action),
    wifiMirrorStart: token => ipcRenderer.invoke('desktop:wifiMirrorStart', token),
    discover: () => ipcRenderer.invoke('desktop:discover'),
    wifiQr: () => ipcRenderer.invoke('desktop:wifiQr'),
    disconnect: () => ipcRenderer.invoke('desktop:disconnect'),
    usbStatus: () => ipcRenderer.invoke('desktop:usbStatus'),
    usb: () => ipcRenderer.invoke('desktop:usb'),
    send: (serial) => ipcRenderer.invoke('desktop:send', serial),
    receive: (serial, name) => ipcRenderer.invoke('desktop:receive', serial, name),
    mirrorStart: serial => ipcRenderer.invoke('desktop:mirrorStart', serial),
    mirrorGesture: values => ipcRenderer.invoke('desktop:mirrorGesture', JSON.stringify(values)),
    mirrorStop: () => ipcRenderer.invoke('desktop:mirrorStop'),
    onMirror(callback) {
      if (typeof callback !== 'function') throw new TypeError('Fonction attendue');
      const listener = (_event, payload) => callback(payload);
      ipcRenderer.on('desktop:mirror', listener);
      return () => { ipcRenderer.removeListener('desktop:mirror', listener); };
    },
    quit: () => ipcRenderer.invoke('desktop:quit'),
  });
}
