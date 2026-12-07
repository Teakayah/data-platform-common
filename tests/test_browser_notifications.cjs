const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const script = readFileSync(path.join(__dirname, '../packages/platform-ui/src/platform_ui/assets/notifications.js'), 'utf8');
const events = [{id: 'incident-1', title: 'New API alert', body: 'Open API Monitor.'}];

function browser(permission, {secure = true, blockStorage = false} = {}) {
  const notifications = [];
  const links = [];
  const storage = new Map();
  let permissionRequests = 0;
  let lock = Promise.resolve();
  class Notification {
    static permission = permission;
    static async requestPermission() {
      permissionRequests++;
      this.permission = 'granted';
    }
    constructor(title, options) {
      notifications.push({title, options, notification: this});
    }
    close() {}
  }
  const window = {
    isSecureContext: secure, Notification,
    focus() {}, location: {href: 'https://console.internal/path?previous=1', assign: target => links.push(target.href)},
  };
  function render(scope) {
    const button = {addEventListener: (_, action) => {button.click = action;}};
    const status = {};
    const host = {
      dataset: {notifications: JSON.stringify({
        scope, events, query: {notification_view: 'api_monitor', env: 'staging'},
        messages: {enabled: 'enabled', blocked: 'blocked', unsupported: 'unsupported', storage_unavailable: 'storage'},
      })},
      isConnected: true, querySelector: selector => selector === 'button' ? button : status,
    };
    vm.runInNewContext(script, {
      document: {currentScript: {previousElementSibling: host}}, window, Notification, URL,
      navigator: {locks: {request: (_, action) => {lock = lock.then(action); return lock;}}},
      localStorage: {
        getItem: key => {
          if (blockStorage) throw new Error('blocked');
          return storage.get(key);
        },
        setItem: (key, value) => storage.set(key, value),
      },
      fetch() { throw new Error('Notifications must not fetch any external resource'); },
    });
    return {button, status};
  }
  return {render, notifications, links, requests: () => permissionRequests, flush: () => lock};
}

test('permission is requested by the browser button and the click stays on the internal site', async () => {
  const instance = browser('default');
  const {button, status} = instance.render('staging');
  assert.equal(instance.requests(), 0);
  assert.equal(instance.notifications.length, 0);
  await button.click();
  await instance.flush();
  assert.equal(instance.requests(), 1);
  assert.equal(status.textContent, 'enabled');
  const [first] = instance.notifications;
  assert.equal(first.title, 'New API alert');
  first.notification.onclick();
  assert.deepEqual(instance.links, ['https://console.internal/path?notification_view=api_monitor&env=staging']);
});

test('refreshes and concurrent tabs deduplicate events per scope', async () => {
  const instance = browser('granted');
  instance.render('staging');
  instance.render('staging');
  await instance.flush();
  assert.equal(instance.notifications.length, 1);
  instance.render('production');
  await instance.flush();
  assert.equal(instance.notifications.length, 2);
});

test('denied, insecure, and storage-blocked browsers keep notification delivery off', async () => {
  for (const [instance, message] of [
    [browser('denied'), 'blocked'],
    [browser('granted', {secure: false}), 'unsupported'],
    [browser('granted', {blockStorage: true}), 'storage'],
  ]) {
    const {button, status} = instance.render('staging');
    await instance.flush();
    assert.equal(status.textContent, message);
    assert.equal(button.hidden, true);
    assert.equal(instance.notifications.length, 0);
  }
});
