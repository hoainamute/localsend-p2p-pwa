from datetime import datetime
import http.server
import json
import os
import socket
import socketserver
import subprocess
import sys
import threading
import urllib.parse
import webbrowser
from pathlib import Path

PORT = 8000
lock = threading.Lock()
state = {"dir": Path.home() / "Downloads", "files": []}
state["dir"].mkdir(parents=True, exist_ok=True)


def get_lan_ip():
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return socket.gethostbyname(socket.gethostname())


def safe_target(folder: Path, raw_name: str) -> Path:
    name = os.path.basename(raw_name.strip().replace("\\", "/")) or "file"
    return folder / name


def pick_folder(initial: Path) -> Path:
    # shortcut: uses Tk or PowerShell folder dialog on Windows, fallback to manual path edit if unavailable
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        chosen = filedialog.askdirectory(initialdir=str(initial), title="Chọn thư mục lưu file")
        root.destroy()
        if chosen:
            return Path(chosen)
    except Exception:
        if sys.platform == "win32":
            ps = (
                "Add-Type -AssemblyName System.Windows.Forms;"
                "$d = New-Object System.Windows.Forms.FolderBrowserDialog;"
                f"$d.SelectedPath = '{initial}';"
                "if ($d.ShowDialog() -eq 'OK') { Write-Output $d.SelectedPath }"
            )
            out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True).stdout.strip()
            if out:
                return Path(out)
    return initial


HTML = """<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>LocalSend</title>
<style>
  * { box-sizing: border-box; font-family: system-ui, -apple-system, sans-serif; }
  body { margin: 0; background: #0f172a; color: #f8fafc; display: flex; justify-content: center; padding: 16px; }
  .card { width: 100%; max-width: 720px; background: #1e293b; border-radius: 16px; padding: 20px; box-shadow: 0 10px 30px rgba(0,0,0,.4); }
  h1 { margin: 0 0 6px; font-size: 1.4rem; }
  .sub { color: #94a3b8; font-size: .9rem; margin-bottom: 16px; }
  .box { background: #0f172a; border: 1px solid #334155; border-radius: 12px; padding: 14px; margin-bottom: 16px; }
  .label { font-size: .78rem; color: #94a3b8; text-transform: uppercase; letter-spacing: .05em; margin-bottom: 8px; }
  .row { display: flex; gap: 8px; align-items: center; }
  input[type=text] { flex: 1; background: #1e293b; border: 1px solid #475569; color: #fff; padding: 8px 10px; border-radius: 8px; font-size: .9rem; }
  button { background: #3b82f6; color: #fff; border: none; padding: 9px 14px; border-radius: 8px; font-weight: 600; cursor: pointer; font-size: .9rem; }
  button:hover { background: #2563eb; }
  button.sec { background: #334155; }
  #qr { background: #fff; padding: 14px; border-radius: 12px; width: fit-content; margin: 12px auto; }
  .url { text-align: center; font-family: monospace; color: #38bdf8; word-break: break-all; font-size: .95rem; }
  .drop { position: relative; border: 2px dashed #38bdf8; border-radius: 14px; padding: 36px 16px; text-align: center; cursor: pointer; background: rgba(56,189,248,.06); display: block; overflow: hidden; }
  .drop input[type=file] { position: absolute; inset: 0; width: 100%; height: 100%; opacity: 0.001; cursor: pointer; font-size: 100px; }
  .bar-wrap { height: 12px; background: #334155; border-radius: 99px; overflow: hidden; margin-top: 12px; display: none; }
  .bar { height: 100%; width: 0%; background: #22c55e; transition: width .1s; }
  .table-wrap { max-height: 420px; overflow-y: auto; }
  table { width: 100%; border-collapse: collapse; font-size: .88rem; }
  th, td { text-align: left; padding: 9px 10px; border-bottom: 1px solid #1e293b; }
  th { color: #94a3b8; font-weight: 600; position: sticky; top: 0; background: #0f172a; }
  td.num { white-space: nowrap; color: #cbd5e1; text-align: right; }
  td.time { white-space: nowrap; color: #94a3b8; }
  .ok { color: #4ade80; }
  .warn { color: #facc15; }
  .err { color: #f87171; }
  .tip { font-size: .8rem; color: #94a3b8; margin-top: 10px; line-height: 1.4; }
</style>
</head>
<body>
<div class="card">
  <h1>📁 LocalSend</h1>
  <div class="sub">Gửi hàng ngàn file, ảnh, video qua Wi-Fi nội bộ (ghi đè nếu trùng tên)</div>

  <div id="pc-panel" style="display:none">
    <div class="box">
      <div class="label">Thư mục lưu file trên máy tính</div>
      <div class="row">
        <input type="text" id="dir-input" placeholder="Đường dẫn thư mục...">
        <button class="sec" onclick="browseDir()">Chọn...</button>
        <button onclick="saveDir()">Lưu</button>
      </div>
    </div>

    <div class="box">
      <div class="label" style="text-align:center">Quét mã QR bằng điện thoại (cùng Wi-Fi)</div>
      <div id="qr"></div>
      <div class="url" id="share-url"></div>
    </div>
  </div>

  <div id="phone-panel" style="display:none">
    <div class="box">
      <div class="label">Gửi file / hình ảnh từ điện thoại</div>
      <div class="drop" id="drop-area">
        <input type="file" id="file-input" multiple>
        <div style="font-size:2.2rem;margin-bottom:8px">📤</div>
        <div><b>Chạm vào đây để chọn Ảnh hoặc File</b><br><span style="color:#94a3b8;font-size:.85rem">Hỗ trợ 1000+ file (tự động ghi đè nếu trùng tên)</span></div>
      </div>
      <div class="tip">💡 <b>Mẹo iPhone khi chọn nhiều ảnh (100+):</b> Trong cửa sổ chọn ảnh của iOS, bấm nút <b>Tùy chọn (Options)</b> ở góc dưới bên trái ➔ chọn <b>Hiện tại (Current)</b> thay vì Tự động để iPhone gửi thẳng file gốc ngay lập tức, không bị đứng chờ iOS nén ảnh.</div>
      <div class="bar-wrap" id="bar-wrap"><div class="bar" id="bar"></div></div>
      <div id="status" style="margin-top:12px;font-size:.92rem;text-align:center;font-weight:500"></div>
    </div>
  </div>

  <div class="box">
    <div class="label">Danh sách file đã nhận (<span id="count">0</span>)</div>
    <div class="table-wrap">
      <table>
        <thead>
          <tr><th>#</th><th>Tên file</th><th>Thời gian</th><th style="text-align:right">Dung lượng</th></tr>
        </thead>
        <tbody id="file-list">
          <tr><td colspan="4" style="text-align:center;color:#64748b">Chưa có file nào</td></tr>
        </tbody>
      </table>
    </div>
  </div>
</div>

<script src="https://cdnjs.cloudflare.com/ajax/libs/qrcodejs/1.0.0/qrcode.min.js"></script>
<script>
const isLocal = ['localhost', '127.0.0.1'].includes(location.hostname);
document.getElementById(isLocal ? 'pc-panel' : 'phone-panel').style.display = 'block';

let currentUrl = '';
let lastSeq = -1;
let isUploading = false;

function esc(s) {
  return s.replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

async function refreshState() {
  if (isUploading && !isLocal) return; // Tránh nghẽn kết nối trên iOS Safari khi đang gửi file
  try {
    const r = await fetch('/api/state');
    const d = await r.json();
    if (isLocal) {
      const inp = document.getElementById('dir-input');
      if (document.activeElement !== inp) inp.value = d.dir;
      if (currentUrl !== d.url) {
        currentUrl = d.url;
        document.getElementById('share-url').textContent = d.url;
        const q = document.getElementById('qr');
        q.innerHTML = '';
        if (window.QRCode) {
          new QRCode(q, { text: d.url, width: 200, height: 200 });
        } else {
          q.innerHTML = `<img src="https://api.qrserver.com/v1/create-qr-code/?size=200x200&data=${encodeURIComponent(d.url)}" width="200" height="200">`;
        }
      }
    }
    if (d.seq !== lastSeq) {
      lastSeq = d.seq;
      document.getElementById('count').textContent = d.total;
      const tbody = document.getElementById('file-list');
      if (!d.files.length) {
        tbody.innerHTML = '<tr><td colspan="4" style="text-align:center;color:#64748b">Chưa có file nào</td></tr>';
      } else {
        tbody.innerHTML = d.files.map(f =>
          `<tr><td class="time">${f.id}</td><td style="word-break:break-all">${esc(f.name)}</td><td class="time">${f.time}</td><td class="num ok">${f.size}</td></tr>`
        ).join('');
      }
    }
  } catch (e) {}
}

async function browseDir() {
  const r = await fetch('/api/browse', { method: 'POST' });
  const d = await r.json();
  document.getElementById('dir-input').value = d.dir;
}

async function saveDir() {
  const dir = document.getElementById('dir-input').value;
  const r = await fetch('/api/dir', { method: 'POST', body: JSON.stringify({ dir }) });
  const d = await r.json();
  if (!r.ok) alert(d.error);
  refreshState();
}

const fileInput = document.getElementById('file-input');
const statusEl = document.getElementById('status');

fileInput.addEventListener('click', () => {
  statusEl.innerHTML = '<span class="warn">⏳ Đang chờ iPhone chuẩn bị ảnh... (nếu chọn 100+ ảnh, iOS có thể mất 5-15 giây trước khi đóng bảng chọn)</span>';
});

fileInput.addEventListener('change', () => {
  if (fileInput.files && fileInput.files.length > 0) {
    uploadFiles(fileInput.files);
  }
});

function sendOneFile(file, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const safeName = file.name || ('image_' + Date.now() + '.jpg');
    xhr.open('POST', '/api/upload?name=' + encodeURIComponent(safeName) + '&t=' + Date.now(), true);
    xhr.setRequestHeader('Content-Type', 'application/octet-stream');
    xhr.timeout = 120000;
    xhr.upload.onprogress = e => {
      if (e.lengthComputable && onProgress) onProgress(e.loaded, e.total);
    };
    xhr.onload = () => (xhr.status >= 200 && xhr.status < 300 ? resolve() : reject('HTTP ' + xhr.status));
    xhr.onerror = () => reject('Lỗi kết nối');
    xhr.ontimeout = () => reject('Quá thời gian');
    xhr.send(file);
  });
}

async function uploadFiles(fileList) {
  // Sao chép danh sách file ngay lập tức trước khi reset input trên iOS
  const files = [];
  for (let i = 0; i < fileList.length; i++) files.push(fileList[i]);
  if (!files.length) return;

  isUploading = true;
  const wrap = document.getElementById('bar-wrap');
  const bar = document.getElementById('bar');
  wrap.style.display = 'block';
  bar.style.width = '2%';

  const total = files.length;
  let done = 0;
  let failed = 0;
  let lastErr = '';
  let idx = 0;
  // iOS Safari hoạt động ổn định nhất với 2 luồng upload tuần tự/song song nhẹ
  const CONCURRENCY = 2;

  statusEl.innerHTML = `<span class="warn">🚀 Bắt đầu tải lên ${total} file...</span>`;

  async function worker() {
    while (idx < total) {
      const i = idx++;
      const f = files[i];
      try {
        await sendOneFile(f, (loaded, size) => {
          const fileFrac = size > 0 ? loaded / size : 0;
          const pct = Math.min(99, Math.round(((done + failed + fileFrac) / total) * 100));
          bar.style.width = pct + '%';
          statusEl.textContent = `Đang gửi (${done + failed + 1}/${total}): ${f.name} (${pct}%)`;
        });
        done++;
      } catch (err) {
        failed++;
        lastErr = String(err);
      }
      const pct = Math.round(((done + failed) / total) * 100);
      bar.style.width = pct + '%';
      statusEl.textContent = `Đã xử lý ${done + failed}/${total} file (${pct}%)...`;
    }
  }

  await Promise.all(Array.from({ length: Math.min(CONCURRENCY, total) }, worker));
  isUploading = false;
  fileInput.value = '';

  if (failed === 0) {
    statusEl.innerHTML = `<span class="ok">✓ Hoàn tất gửi ${done}/${total} file thành công!</span>`;
  } else {
    statusEl.innerHTML = `<span class="err">Đã gửi ${done}/${total} file (Lỗi ${failed} file: ${esc(lastErr)})</span>`;
  }
  refreshState();
}

refreshState();
setInterval(refreshState, 1500);
</script>
</body>
</html>
"""


def fmt_size(num: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if num < 1024:
            return f"{num:.0f} {unit}" if unit == "B" else f"{num:.1f} {unit}"
        num /= 1024
    return f"{num:.1f} TB"


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    request_queue_size = 128


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _json(self, data: dict, code=200):
        body = json.dumps(data).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/api/state"):
            url = f"http://{get_lan_ip()}:{PORT}"
            with lock:
                total = len(state["files"])
                recent = state["files"][-500:][::-1]
            return self._json({"dir": str(state["dir"]), "url": url, "total": total, "seq": total, "files": recent})
        body = HTML.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        length = int(self.headers.get("Content-Length", 0))

        if parsed.path == "/api/browse":
            state["dir"] = pick_folder(state["dir"])
            return self._json({"dir": str(state["dir"])})

        if parsed.path == "/api/dir":
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            target = Path(payload.get("dir", "")).expanduser()
            try:
                target.mkdir(parents=True, exist_ok=True)
                state["dir"] = target.resolve()
                return self._json({"dir": str(state["dir"])})
            except Exception as e:
                return self._json({"error": str(e)}, 400)

        if parsed.path == "/api/upload":
            qs = urllib.parse.parse_qs(parsed.query)
            raw_name = qs.get("name", ["file"])[0]
            dest = safe_target(state["dir"], raw_name)
            remaining = length
            with open(dest, "wb") as f:
                while remaining > 0:
                    chunk = self.rfile.read(min(262144, remaining))
                    if not chunk:
                        break
                    f.write(chunk)
                    remaining -= len(chunk)
            now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            with lock:
                item = {"id": len(state["files"]) + 1, "name": dest.name, "time": now, "size": fmt_size(length)}
                state["files"].append(item)
            print(f"[{now}] Đã lưu: {dest.name} ({fmt_size(length)})")
            return self._json({"saved": dest.name})


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            p1 = safe_target(t, "../../evil.png")
            p1.write_bytes(b"old")
            p2 = safe_target(t, "evil.png")
            p2.write_bytes(b"new")
            assert p1 == p2 and p2.read_bytes() == b"new"
        print("Self-test OK")
        sys.exit(0)

    url = f"http://{get_lan_ip()}:{PORT}"
    print("=== LocalSend đang chạy ===")
    print(f"1. Giao diện Máy tính : http://localhost:{PORT}")
    print(f"2. Địa chỉ Điện thoại : {url}")
    print(f"3. Thư mục lưu mặc định: {state['dir']}")
    webbrowser.open(f"http://localhost:{PORT}")
    Server(("0.0.0.0", PORT), Handler).serve_forever()
