const { it } = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { SerialWorkerClient } = require('../serial-worker-client.cjs');

function childProcess() {
  const child = new EventEmitter();
  child.sent = [];
  child.kills = 0;
  child.postMessage = message => child.sent.push(message);
  child.kill = () => { child.kills++; child.emit('exit', 0); };
  return child;
}

it('allows cold process startup, then enforces the shorter serial operation deadline', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const child = childProcess();
  const client = new SerialWorkerClient({ child, startupMs: 100, operationMs: 20 });
  const listing = client.request('list');
  t.mock.timers.tick(50);
  assert.equal(child.kills, 0);
  child.emit('message', { type: 'ready' });
  t.mock.timers.tick(19);
  child.emit('message', { requestId: child.sent[0].requestId, ok: true, value: [{ path: 'COM12' }] });
  assert.deepEqual(await listing, [{ path: 'COM12' }]);
  const stalled = assert.rejects(client.request('open', { path: 'COM12' }), /serial_operation_timeout/);
  t.mock.timers.tick(20);
  await stalled;
  assert.equal(child.kills, 1);
});

it('terminates a worker that never becomes ready without leaving requests pending', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const child = childProcess();
  const client = new SerialWorkerClient({ child, startupMs: 100, operationMs: 20 });
  const stalled = assert.rejects(client.request('list'), /serial_operation_timeout/);
  t.mock.timers.tick(100);
  await stalled;
  assert.equal(child.kills, 1);
  assert.equal(client.exited, true);
});
