const http = require('http');
const crypto = require('crypto');
const fs = require('fs');
const os = require('os');
const path = require('path');

const PORT = Number(process.env.PORT || 3000);
const PUBLIC_DIR = path.join(__dirname, 'public');
const WS_GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11';

function computeBuildVersion() {
  const hash = crypto.createHash('sha1');
  for (const f of ['index.html', 'sw.js', 'manifest.json']) {
    const p = path.join(PUBLIC_DIR, f);
    if (fs.existsSync(p)) hash.update(fs.readFileSync(p));
  }
  return hash.digest('hex').slice(0, 10);
}
const BUILD_VERSION = computeBuildVersion();

const MIME = {
  '.html': 'text/html; charset=utf-8',
  '.json': 'application/manifest+json; charset=utf-8',
  '.js': 'application/javascript; charset=utf-8',
  '.png': 'image/png',
  '.svg': 'image/svg+xml',
  '.ico': 'image/x-icon',
};

function getLanIp() {
  const candidates = [];
  for (const [name, ifaces] of Object.entries(os.networkInterfaces())) {
    for (const iface of ifaces || []) {
      if (iface.family === 'IPv4' && !iface.internal) {
        const isVpn = /vpn|tun|tap|vethernet|wsl|docker|vmware|virtual/i.test(name);
        const isPrivate = iface.address.startsWith('192.168.') || iface.address.startsWith('10.') || /^172\.(1[6-9]|2\d|3[0-1])\./.test(iface.address);
        candidates.push({ address: iface.address, score: (isPrivate ? 2 : 0) + (isVpn ? -3 : 1) });
      }
    }
  }
  candidates.sort((a, b) => b.score - a.score);
  return candidates[0]?.address || '127.0.0.1';
}

function getDefaultRoom(req) {
  const fwd = (req.headers['x-forwarded-for'] || '').split(',')[0].trim();
  const raw = (fwd || req.socket.remoteAddress || '').replace(/^::ffff:/, '');
  // Group loopback and private LAN addresses together when running locally on a Wi-Fi network
  if (
    !raw ||
    raw === '::1' ||
    raw.startsWith('127.') ||
    raw.startsWith('192.168.') ||
    raw.startsWith('10.') ||
    /^172\.(1[6-9]|2\d|3[0-1])\./.test(raw)
  ) {
    return 'lan:local';
  }
  return `ip:${raw}`;
}

function wsFrame(data, opcode = 0x1) {
  const payload = Buffer.isBuffer(data) ? data : Buffer.from(data);
  const len = payload.length;
  let header;
  if (len < 126) {
    header = Buffer.from([0x80 | opcode, len]);
  } else if (len < 65536) {
    header = Buffer.alloc(4);
    header[0] = 0x80 | opcode;
    header[1] = 126;
    header.writeUInt16BE(len, 2);
  } else {
    header = Buffer.alloc(10);
    header[0] = 0x80 | opcode;
    header[1] = 127;
    header.writeBigUInt64BE(BigInt(len), 2);
  }
  return Buffer.concat([header, payload]);
}

function createServer() {
  const peers = new Map(); // id -> { id, name, device, room, send, socket }
  const rooms = new Map(); // room -> Set<id>

  function roomPeers(room) {
    const ids = rooms.get(room);
    if (!ids) return [];
    return [...ids].map((id) => {
      const p = peers.get(id);
      return p ? { id: p.id, name: p.name, device: p.device } : null;
    }).filter(Boolean);
  }

  function broadcastRoom(room) {
    const ids = rooms.get(room);
    if (!ids) return;
    // Keep only the newest live socket per device (dedupe by clientId, and by ip+name+device for Safari/PWA duplicates)
    const byKey = new Map();
    for (const id of ids) {
      const p = peers.get(id);
      if (!p || p.socket.destroyed) continue;
      const key = p.clientId ? `cid:${p.clientId}` : `dev:${p.ip}|${p.name}|${p.device}`;
      byKey.set(key, p);
    }
    // Second pass: if same IP + exact same name + device (e.g. Safari & installed PWA on same iPhone), keep newest
    const byIdentity = new Map();
    for (const p of byKey.values()) {
      byIdentity.set(`${p.ip}|${p.name}|${p.device}`, p);
    }
    const list = [...byIdentity.values()].map((p) => ({
      id: p.id,
      clientId: p.clientId || p.id,
      name: p.name,
      device: p.device,
    }));
    for (const id of ids) {
      const p = peers.get(id);
      if (p) {
        const myKey = p.clientId || p.id;
        const myIdent = `${p.ip}|${p.name}|${p.device}`;
        p.send({
          type: 'peers',
          selfId: p.id,
          room,
          peers: list.filter((x) => {
            const xp = peers.get(x.id);
            const xIdent = xp ? `${xp.ip}|${xp.name}|${xp.device}` : '';
            return x.id !== id && x.clientId !== myKey && xIdent !== myIdent;
          }),
        });
      }
    }
  }

  function leaveRoom(peer) {
    if (!peer.room) return;
    const set = rooms.get(peer.room);
    if (set) {
      set.delete(peer.id);
      if (set.size === 0) rooms.delete(peer.room);
      else broadcastRoom(peer.room);
    }
    peer.room = null;
  }

  function joinRoom(peer, room) {
    if (peer.room === room) return broadcastRoom(room);
    leaveRoom(peer);
    peer.room = room;
    if (!rooms.has(room)) rooms.set(room, new Set());
    rooms.get(room).add(peer.id);
    broadcastRoom(room);
  }

  const server = http.createServer((req, res) => {
    const urlPath = (req.url || '/').split('?')[0];
    if (urlPath === '/health') {
      res.writeHead(200, { 'Content-Type': 'application/json' });
      return res.end(JSON.stringify({ ok: true, peers: peers.size, version: BUILD_VERSION }));
    }
    if (urlPath === '/sw.js') {
      const swPath = path.join(PUBLIC_DIR, 'sw.js');
      const body = fs.readFileSync(swPath, 'utf8').replace('__BUILD_VERSION__', BUILD_VERSION);
      res.writeHead(200, {
        'Content-Type': 'application/javascript; charset=utf-8',
        'Cache-Control': 'no-cache, no-store, must-revalidate',
      });
      return res.end(body);
    }
    const rel = urlPath === '/' ? 'index.html' : urlPath.replace(/^\/+/, '');
    const filePath = path.resolve(PUBLIC_DIR, rel);
    if (!filePath.startsWith(PUBLIC_DIR) || !fs.existsSync(filePath) || fs.statSync(filePath).isDirectory()) {
      res.writeHead(404);
      return res.end('Not found');
    }
    const ext = path.extname(filePath);
    res.writeHead(200, {
      'Content-Type': MIME[ext] || 'application/octet-stream',
      'Cache-Control': ext === '.html' || ext === '.json' ? 'no-cache, no-store, must-revalidate' : 'public, max-age=3600',
    });
    fs.createReadStream(filePath).pipe(res);
  });

  server.on('upgrade', (req, socket) => {
    const urlPath = (req.url || '').split('?')[0];
    const key = req.headers['sec-websocket-key'];
    if (urlPath !== '/ws' || !key) return socket.destroy();

    const accept = crypto.createHash('sha1').update(key + WS_GUID).digest('base64');
    socket.write(
      'HTTP/1.1 101 Switching Protocols\r\n' +
      'Upgrade: websocket\r\n' +
      'Connection: Upgrade\r\n' +
      `Sec-WebSocket-Accept: ${accept}\r\n\r\n`
    );

    const id = crypto.randomBytes(6).toString('hex');
    const defaultRoom = getDefaultRoom(req);
    const fwd = (req.headers['x-forwarded-for'] || '').split(',')[0].trim();
    const clientIp = (fwd || req.socket.remoteAddress || '').replace(/^::ffff:/, '');
    const peer = {
      id,
      clientId: null,
      ip: clientIp,
      name: 'Thiết bị mới',
      device: 'phone',
      room: null,
      alive: true,
      socket,
      send(obj) {
        if (!socket.destroyed) socket.write(wsFrame(JSON.stringify(obj)));
      },
    };
    peers.set(id, peer);

    // Heartbeat: terminate zombie sockets left behind when a phone locks screen or reloads
    const pingTimer = setInterval(() => {
      if (socket.destroyed) return clearInterval(pingTimer);
      if (!peer.alive) return socket.destroy();
      peer.alive = false;
      socket.write(wsFrame(Buffer.alloc(0), 0x9));
    }, 15000);

    let buf = Buffer.alloc(0);
    socket.on('data', (chunk) => {
      buf = Buffer.concat([buf, chunk]);
      while (buf.length >= 2) {
        const opcode = buf[0] & 0x0f;
        const masked = (buf[1] & 0x80) !== 0;
        let len = buf[1] & 0x7f;
        let offset = 2;
        if (len === 126) {
          if (buf.length < 4) return;
          len = buf.readUInt16BE(2);
          offset = 4;
        } else if (len === 127) {
          if (buf.length < 10) return;
          len = Number(buf.readBigUInt64BE(2));
          offset = 10;
        }
        const maskLen = masked ? 4 : 0;
        if (buf.length < offset + maskLen + len) return;

        const payload = Buffer.alloc(len);
        if (masked) {
          const mask = buf.subarray(offset, offset + 4);
          const data = buf.subarray(offset + 4, offset + 4 + len);
          for (let i = 0; i < len; i++) payload[i] = data[i] ^ mask[i & 3];
        } else {
          buf.copy(payload, 0, offset, offset + len);
        }
        buf = buf.subarray(offset + maskLen + len);

        peer.alive = true;
        if (opcode === 0x8) return socket.end();
        if (opcode === 0xA) continue; // pong
        if (opcode === 0x9) {
          socket.write(wsFrame(payload, 0xA));
          continue;
        }
        if (opcode !== 0x1) continue;

        let msg;
        try {
          msg = JSON.parse(payload.toString('utf8'));
        } catch {
          continue;
        }

        if (msg.type === 'ping') {
          peer.send({ type: 'pong' });
        } else if (msg.type === 'join') {
          peer.clientId = String(msg.clientId || '').trim().slice(0, 32) || null;
          peer.name = String(msg.name || 'Thiết bị').slice(0, 40);
          peer.device = String(msg.device || 'phone').slice(0, 16);
          // Evict any previous stale socket belonging to the same clientId
          if (peer.clientId) {
            for (const [oldId, oldPeer] of peers.entries()) {
              if (oldId !== peer.id && oldPeer.clientId === peer.clientId) {
                oldPeer.socket.destroy();
              }
            }
          }
          const code = String(msg.roomCode || '').trim().toUpperCase().slice(0, 12);
          joinRoom(peer, code ? `room:${code}` : defaultRoom);
        } else if (msg.to || msg.toClientId) {
          let target = msg.to ? peers.get(msg.to) : null;
          // Fallback to clientId if target reconnected with a new socket while sender was picking files
          if ((!target || target.socket.destroyed) && msg.toClientId) {
            for (const p of peers.values()) {
              if (!p.socket.destroyed && p.room === peer.room && p.clientId === msg.toClientId) {
                target = p;
                break;
              }
            }
          }
          if (target && !target.socket.destroyed && target.room && target.room === peer.room) {
            target.send({ ...msg, from: peer.id, fromClientId: peer.clientId, fromName: peer.name });
          } else if (msg.type === 'transfer-req' && msg.reqId) {
            peer.send({ type: 'peer-offline', reqId: msg.reqId });
          }
        }
      }
    });

    const cleanup = () => {
      clearInterval(pingTimer);
      leaveRoom(peer);
      peers.delete(id);
    };
    socket.on('close', cleanup);
    socket.on('error', cleanup);
  });

  return server;
}

if (require.main === module) {
  if (process.argv.includes('--self-test')) {
    const net = require('net');
    const server = createServer();
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address();
      http.get(`http://127.0.0.1:${port}/manifest.json`, (res) => {
        if (res.statusCode !== 200) throw new Error('manifest status ' + res.statusCode);
        res.resume();

        function connectWs(name, onMsg) {
          return new Promise((resolve) => {
            const sock = net.connect(port, '127.0.0.1', () => {
              const key = crypto.randomBytes(16).toString('base64');
              sock.write(
                `GET /ws HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: ${key}\r\nSec-WebSocket-Version: 13\r\n\r\n`
              );
            });
            let upgraded = false;
            let b = Buffer.alloc(0);
            sock.on('data', (d) => {
              b = Buffer.concat([b, d]);
              if (!upgraded) {
                const idx = b.indexOf('\r\n\r\n');
                if (idx === -1) return;
                upgraded = true;
                b = b.subarray(idx + 4);
                const send = (obj) => {
                  const p = Buffer.from(JSON.stringify(obj));
                  const mask = crypto.randomBytes(4);
                  const masked = Buffer.alloc(p.length);
                  for (let i = 0; i < p.length; i++) masked[i] = p[i] ^ mask[i & 3];
                  const hdr = p.length < 126
                    ? Buffer.from([0x81, 0x80 | p.length])
                    : Buffer.from([0x81, 0x80 | 126, p.length >> 8, p.length & 0xff]);
                  sock.write(Buffer.concat([hdr, mask, masked]));
                };
                send({ type: 'join', name, device: 'phone' });
                resolve({ sock, send });
              }
              while (b.length >= 2) {
                let len = b[1] & 0x7f, off = 2;
                if (len === 126) { if (b.length < 4) return; len = b.readUInt16BE(2); off = 4; }
                if (b.length < off + len) return;
                const txt = b.subarray(off, off + len).toString('utf8');
                b = b.subarray(off + len);
                onMsg(JSON.parse(txt));
              }
            });
          });
        }

        let gotRelay = false;
        let peerA;
        connectWs('iPhone A', (m) => {
          if (m.type === 'peers' && m.peers.length === 1 && !gotRelay) {
            peerA.send({ type: 'signal', to: m.peers[0].id, payload: 'hello-p2p' });
          }
        }).then((a) => {
          peerA = a;
          return connectWs('Android B', (m) => {
            if (m.type === 'signal' && m.payload === 'hello-p2p') {
              gotRelay = true;
              a.sock.destroy();
              server.close(() => {
                console.log('Self-test OK');
                process.exit(0);
              });
            }
          });
        });
      });
    });
  } else {
    const server = createServer();
    server.listen(PORT, '0.0.0.0', () => {
      const ip = getLanIp();
      console.log('=== LocalSend P2P PWA đang chạy ===');
      console.log(`- Máy tính  : http://localhost:${PORT}`);
      console.log(`- Wi-Fi LAN : http://${ip}:${PORT}`);
      console.log('Mở địa chỉ trên ở các thiết bị cùng Wi-Fi để gửi file 2 chiều P2P (không qua server).');
    });
  }
}
