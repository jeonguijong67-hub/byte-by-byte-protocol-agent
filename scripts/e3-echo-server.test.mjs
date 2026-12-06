import test from 'node:test';
import assert from 'node:assert/strict';
import net from 'node:net';
import { startEchoServer } from './e3-echo-server.mjs';

const exchange = (port, payload) => new Promise((resolve, reject) => {
  const chunks = [];
  const socket = net.connect({ host: '127.0.0.1', port, allowHalfOpen: true }, () => socket.end(payload));
  socket.on('data', chunk => chunks.push(chunk));
  socket.on('end', () => resolve(Buffer.concat(chunks).toString()));
  socket.on('error', reject);
});

test('echo server replies with the whole request after the client half-closes', async () => {
  const lines = [];
  const server = await startEchoServer({ host: '127.0.0.1', port: 0, log: line => lines.push(line) });
  try {
    const { port } = server.address();
    assert.equal(await exchange(port, 'alpha beta'), 'alpha beta');
    assert.equal(await exchange(port, ''), '');
    assert.equal(server.stats.accepted, 2);
  } finally {
    await new Promise(resolve => server.close(resolve));
  }
  assert.match(lines[0], /echo listening on 127\.0\.0\.1:\d+ backlog 1024/);
});
