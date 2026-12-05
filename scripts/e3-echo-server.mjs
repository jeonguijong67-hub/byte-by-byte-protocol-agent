// E3 control server: stands in for the N10 server behind the same Docker port and relay.
// Each connection gets its whole request back after the client half-closes.
// Usage: node scripts/e3-echo-server.mjs [HOST] [PORT]   (default 127.0.0.1 19010)
import net from 'node:net';
import { fileURLToPath } from 'node:url';

export function startEchoServer({ host = '127.0.0.1', port = 19010, log = console.log } = {}) {
  const stats = { accepted: 0, errors: 0 };
  let second = { accepted: 0, errors: 0 };
  const server = net.createServer({ allowHalfOpen: true }, socket => {
    stats.accepted++; second.accepted++;
    const chunks = [];
    socket.on('data', chunk => chunks.push(chunk));
    socket.on('end', () => socket.end(Buffer.concat(chunks)));
    socket.on('error', error => {
      stats.errors++; second.errors++;
      log(`${new Date().toISOString()} socket error ${error.code || error.message}`);
    });
  });
  // One line per busy second, so accepted connections can be lined up with the load generator's failure times.
  const ticker = setInterval(() => {
    if (second.accepted || second.errors)
      log(`${new Date().toISOString()} accepted=${second.accepted} errors=${second.errors}`);
    second = { accepted: 0, errors: 0 };
  }, 1000);
  server.on('close', () => clearInterval(ticker));
  server.stats = stats;
  return new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen({ host, port: Number(port), backlog: 1024 }, () => {
      log(`${new Date().toISOString()} echo listening on ${host}:${server.address().port} backlog 1024`);
      resolve(server);
    });
  });
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const [host, port] = process.argv.slice(2);
  await startEchoServer({ host, port });
}
