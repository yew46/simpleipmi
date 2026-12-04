import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import vm from 'node:vm';

const html = fs.readFileSync(
  new URL('../exoanchor_toolkit/toolkit_ui.html', import.meta.url),
  'utf8',
);
const script = html.match(/<script\b[^>]*>([\s\S]*?)<\/script>/)[1];
const info = version => ({
  version,
  board: `board-${version}`,
  chip: 'esp32p4',
  flash_size: '16MB',
  flash_mode: 'dio',
  flash_frequency: '80m',
  segments: [{}, {}],
});
const flush = async () => {
  for (let i = 0; i < 5; i += 1) {
    await Promise.resolve();
  }
};

class Element {
  constructor(tag = 'div') {
    this.tag = tag;
    this.children = [];
    this.listeners = {};
    this.value = '';
    this.dataset = {};
    this._text = '';
    this.hidden = false;
    const classes = new Set();
    this.classList = {
      add: name => classes.add(name),
      remove: name => classes.delete(name),
      toggle: (name, value) => value ? classes.add(name) : classes.delete(name),
    };
  }

  set textContent(value) {
    this._text = String(value);
    this.children = [];
  }

  get textContent() {
    return this._text + this.children.map(child => child.textContent).join('');
  }

  set innerHTML(_) {
    throw new Error('Dynamic content must remain plain text');
  }

  append(...children) {
    this.children.push(...children);
  }

  replaceChildren(...children) {
    this._text = '';
    this.children = children;
  }

  get lastElementChild() {
    return this.children.at(-1);
  }

  get options() {
    return this.children;
  }

  addEventListener(type, handler) {
    (this.listeners[type] ??= []).push(handler);
  }

  emit(type) {
    for (const handler of this.listeners[type] ?? []) {
      handler({ target: this });
    }
  }

  querySelectorAll() {
    return [];
  }

  setAttribute() {}
}

async function harness() {
  const elements = new Map();
  const get = id => {
    if (!elements.has(id)) {
      elements.set(id, new Element());
    }
    return elements.get(id);
  };
  get('runtimeState').append(new Element('span'));
  get('releaseVersion').value = 'firmware-v1';
  const requests = [];
  const pending = [];
  const context = vm.createContext({
    URLSearchParams,
    location: { search: '?token=test-only' },
    window: { open() {} },
    document: {
      getElementById: get,
      createElement: tag => new Element(tag),
      querySelectorAll: () => [],
    },
    requestAnimationFrame: () => 0,
    setTimeout: () => 0,
    fetch(path, options) {
      if (path === '/api/ports') {
        return Promise.resolve({
          ok: true,
          json: async () => ({ ok: true, ports: [] }),
        });
      }
      requests.push({ path, payload: JSON.parse(options.body) });
      return new Promise(resolve => pending.push(resolve));
    },
  });
  vm.runInContext(script, context);
  await flush();
  const h = {
    get,
    requests,
    pending,
    run: name => context[name](),
    edit(path) {
      get('packagePath').value = path;
      get('packagePath').emit('input');
    },
    summary() {
      return Object.fromEntries(
        get('firmwareSummary').children.map(row => row.children.map(cell => cell.textContent)),
      );
    },
    reply(payload) {
      assert.ok(pending.length, 'operation must have requested the API');
      pending.shift()({
        ok: true,
        status: 200,
        json: async () => ({ ok: true, ...payload }),
      });
    },
    fail(message) {
      assert.ok(pending.length, 'operation must have requested the API');
      pending.shift()({
        ok: false,
        status: 400,
        json: async () => ({ ok: false, error: message }),
      });
    },
    confirm(accepted) {
      get(accepted ? 'confirmAccept' : 'confirmCancel').onclick();
    },
    async verified(path = '/A', version = 'A') {
      h.edit(path);
      const operation = h.run('verifyFirmware');
      h.reply({ package: info(version) });
      await operation;
      assert.equal(h.summary().状态, '校验通过');
    },
  };
  return h;
}

test('same-path verification clears old success, renders errors as text, and retries', async () => {
  const h = await harness();
  await h.verified();
  const operation = h.run('verifyFirmware');
  const progress = h.summary();
  const error = '<img src=x onerror=alert(1)> unreadable image';
  h.fail(error);
  await operation;
  assert.deepEqual(h.summary(), { 状态: '校验失败', 错误: error });
  assert.deepEqual(progress, { 状态: '校验中' });
  await h.verified('/A', 'A-repaired');
  assert.equal(h.summary().Version, 'A-repaired');
});

test('editing the package path clears success and failure details immediately', async () => {
  const h = await harness();
  await h.verified();
  h.edit('/B');
  assert.deepEqual(h.summary(), { 状态: '尚未校验' });
  const operation = h.run('verifyFirmware');
  h.fail('missing package');
  await operation;
  h.edit('/C');
  assert.deepEqual(h.summary(), { 状态: '尚未校验' });
});

test('verification ignores stale success and failure even after A-B-A path edits', async () => {
  for (const fail of [false, true]) {
    const h = await harness();
    await h.verified();
    const operation = h.run('verifyFirmware');
    h.edit('/B');
    h.edit('/A');
    if (fail) {
      h.fail('old failure');
    } else {
      h.reply({ package: info('old result') });
    }
    await operation;
    assert.equal(h.get('packagePath').value, '/A');
    assert.deepEqual(h.summary(), { 状态: '尚未校验' });
  }
});

test('downloads replace stale details with progress, failure, or the new verified package', async () => {
  const h = await harness();
  await h.verified();
  let operation = h.run('downloadFirmware');
  const progress = h.summary();
  h.fail('download interrupted');
  await operation;
  assert.deepEqual(h.summary(), { 状态: '下载失败', 错误: 'download interrupted' });
  assert.deepEqual(progress, { 状态: '下载中' });
  operation = h.run('downloadFirmware');
  h.reply({
    download: {
      directory: '/downloaded',
      package: info('downloaded'),
      release: { tag: 'firmware-v1' },
    },
  });
  await operation;
  assert.equal(h.get('packagePath').value, '/downloaded');
  assert.equal(h.summary().Version, 'downloaded');
});

test('edited paths are not overwritten by stale download success or failure', async () => {
  for (const fail of [false, true]) {
    const h = await harness();
    await h.verified();
    const operation = h.run('downloadFirmware');
    h.edit('/B');
    h.edit('/A');
    if (fail) {
      h.fail('old download failure');
    } else {
      h.reply({
        download: {
          directory: '/old-download',
          package: info('old'),
          release: { tag: 'firmware-v1' },
        },
      });
    }
    await operation;
    assert.equal(h.get('packagePath').value, '/A');
    assert.deepEqual(h.summary(), { 状态: '尚未校验' });
  }
});

test('choosing a package resets the card while a cancelled chooser preserves it', async () => {
  const h = await harness();
  await h.verified();
  const previous = h.summary();
  let operation = h.run('choosePackage');
  h.fail('selection cancelled');
  await operation;
  assert.equal(h.get('packagePath').value, '/A');
  assert.deepEqual(h.summary(), previous);
  operation = h.run('choosePackage');
  h.reply({ path: '/chosen' });
  await operation;
  assert.equal(h.get('packagePath').value, '/chosen');
  assert.deepEqual(h.summary(), { 状态: '尚未校验' });
});

test('a path edit during flash confirmation prevents submission, including A-B-A edits', async () => {
  const h = await harness();
  await h.verified();
  const previousRequests = h.requests.length;
  const operation = h.run('flashFirmware');
  h.edit('/B');
  h.edit('/A');
  h.confirm(true);
  await flush();
  // Settle any erroneous submission so the regression fails without hanging.
  if (h.pending.length) {
    h.reply({ package: info('A'), output: [] });
  }
  await operation;
  assert.equal(h.requests.length, previousRequests);
  assert.deepEqual(h.summary(), { 状态: '尚未校验' });
});

test('normal flash submits the confirmed package and renders its result', async () => {
  const h = await harness();
  await h.verified();
  const operation = h.run('flashFirmware');
  h.confirm(true);
  await flush();
  assert.equal(h.requests.at(-1).path, '/api/firmware/flash');
  assert.equal(h.requests.at(-1).payload.package, '/A');
  const progress = h.summary();
  h.reply({ package: info('flashed'), output: ['completed'] });
  await operation;
  assert.notEqual(progress.状态, '校验通过');
  assert.equal(progress.Version, undefined);
  assert.equal(h.summary().Version, 'flashed');
  assert.equal(h.summary().状态, '校验通过');
});

test('flash completion cannot overwrite the summary for an edited path', async () => {
  for (const fail of [false, true]) {
    const h = await harness();
    await h.verified();
    const operation = h.run('flashFirmware');
    h.confirm(true);
    await flush();
    h.edit('/B');
    if (fail) {
      h.fail('old flash error');
    } else {
      h.reply({ package: info('A'), output: [] });
    }
    await operation;
    assert.equal(h.get('packagePath').value, '/B');
    assert.deepEqual(h.summary(), { 状态: '尚未校验' });
  }
});

test('same-path flash failure clears old package details and confirmation cancellation preserves them', async () => {
  const h = await harness();
  await h.verified();
  const previous = h.summary();
  const count = h.requests.length;
  let operation = h.run('flashFirmware');
  h.confirm(false);
  await operation;
  assert.deepEqual(h.summary(), previous);
  assert.equal(h.requests.length, count);
  operation = h.run('flashFirmware');
  h.confirm(true);
  await flush();
  h.fail('device disconnected');
  await operation;
  assert.equal(h.summary().Version, undefined);
  assert.equal(h.summary().错误, 'device disconnected');
  assert.notEqual(h.summary().状态, '校验通过');
});
