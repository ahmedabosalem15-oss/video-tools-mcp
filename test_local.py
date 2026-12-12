#!/usr/bin/env python3
"""Local proof for the MCP server: starts it, calls every tool with a real sample,
and records wall time plus the peak RSS of the whole process tree for each call.

Peak RSS is sampled from /proc every 100 ms across the server and all of its children
(ffmpeg, edge-tts, auto-editor, ...), which is what a 512 MB instance would have to hold.
"""
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path('/home/sandbox/mcp_video')
EVID = ROOT / 'evidence'
EVID.mkdir(exist_ok=True)
PORT = 8137
BASE = f'http://127.0.0.1:{PORT}'
TOKEN = 'testtoken'
H = {'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream',
     'Authorization': f'Bearer {TOKEN}'}


def rss_tree_kb(pid):
    """Sum RSS of a process and its descendants, in kB."""
    total = 0
    try:
        pids = [pid]
        seen = set()
        while pids:
            p = pids.pop()
            if p in seen:
                continue
            seen.add(p)
            try:
                with open(f'/proc/{p}/status') as f:
                    for line in f:
                        if line.startswith('VmRSS:'):
                            total += int(line.split()[1])
                            break
                with open(f'/proc/{p}/task/{p}/children') as f:
                    pids += [int(x) for x in f.read().split()]
            except (FileNotFoundError, ProcessLookupError):
                pass
    except Exception:
        pass
    return total


class Sampler(threading.Thread):
    def __init__(self, pid):
        super().__init__(daemon=True)
        self.pid = pid
        self.peak = 0
        self.stop_flag = False

    def run(self):
        while not self.stop_flag:
            self.peak = max(self.peak, rss_tree_kb(self.pid))
            time.sleep(0.1)


sess = None


def post(payload, timeout=900):
    global sess
    h = dict(H)
    if sess:
        h['Mcp-Session-Id'] = sess
    req = urllib.request.Request(f'{BASE}/mcp', data=json.dumps(payload).encode(),
                                 headers=h, method='POST')
    with urllib.request.urlopen(req, timeout=timeout) as r:
        sid = r.headers.get('Mcp-Session-Id')
        if sid:
            sess = sid
        raw = r.read().decode()
    for line in raw.splitlines():
        if line.startswith('data: '):
            return json.loads(line[6:])
    return json.loads(raw) if raw.strip() else None


def call(name, args, sampler):
    sampler.peak = 0
    t0 = time.time()
    res = post({'jsonrpc': '2.0', 'id': 9, 'method': 'tools/call',
                'params': {'name': name, 'arguments': args}})
    dt = time.time() - t0
    body = res['result']
    if body.get('isError'):
        return {'tool': name, 'ok': False, 'seconds': round(dt, 1),
                'peak_mb': round(sampler.peak / 1024), 'error': body['content'][0]['text'][:300]}
    payload = body.get('structuredContent')
    if payload is None:
        payload = json.loads(body['content'][0]['text'])
    return {'tool': name, 'ok': True, 'seconds': round(dt, 1),
            'peak_mb': round(sampler.peak / 1024), 'result': payload}


def local_path(payload):
    return '/tmp/mcp-video-test/out/' + payload['file'].split('/files/', 1)[1]


def download(url, dest):
    with urllib.request.urlopen(url, timeout=60) as r, open(dest, 'wb') as f:
        shutil.copyfileobj(r, f)
    return dest


def main():
    env = dict(os.environ)
    env.update({'MCP_TOKEN': TOKEN, 'MCP_PUBLIC_URL': BASE, 'PORT': str(PORT),
                'MCP_WORKDIR': '/tmp/mcp-video-test',
                'MCP_FONTS_DIR': str(ROOT / 'fonts')})
    shutil.rmtree('/tmp/mcp-video-test', ignore_errors=True)
    srv = subprocess.Popen([sys.executable, 'server.py'], cwd=ROOT, env=env,
                           stdout=open('/tmp/mcpsrv.log', 'w'), stderr=subprocess.STDOUT)
    sampler = Sampler(srv.pid)
    sampler.start()
    try:
        for _ in range(60):
            try:
                urllib.request.urlopen(f'{BASE}/files/', timeout=2)
                break
            except Exception:
                time.sleep(0.5)
        post({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
              'params': {'protocolVersion': '2025-06-18', 'capabilities': {},
                         'clientInfo': {'name': 'local-proof', 'version': '1'}}})
        post({'jsonrpc': '2.0', 'method': 'notifications/initialized'})
        tools = [t['name'] for t in post({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})['result']['tools']]
        print('TOOLS:', tools)

        rows = []
        ar = 'النهارده هنشرح الفرق بين المضارع البسيط والمضارع المستمر وده سؤال بييجي كل سنة في الامتحان'

        r = call('tts_narrate', {'text': ar, 'voice': 'ar-EG-ShakirNeural'}, sampler)
        rows.append(r)
        tts_path = local_path(r['result']) if r['ok'] else None

        r = call('media_probe', {'source': tts_path}, sampler); rows.append(r)
        r = call('normalize_loudness', {'source': tts_path, 'target_lufs': -16}, sampler); rows.append(r)
        norm_path = local_path(r['result']) if r['ok'] else None

        r = call('burn_captions', {'source': norm_path, 'script': ar, 'box_color': '#14202e'}, sampler)
        rows.append(r)
        if r['ok']:
            cap = local_path(r['result'])
            subprocess.run(['ffmpeg', '-y', '-v', 'error', '-ss', '2', '-i', cap,
                            '-frames:v', '1', str(EVID / 'captions_frame.png')], check=False)

        # a clip with real silence in it, for cut_silence
        src = '/tmp/with_silence.mp4'
        subprocess.run(['ffmpeg', '-y', '-v', 'error', '-f', 'lavfi',
                        '-i', 'color=c=0x14202e:s=640x360:r=30:d=6',
                        '-f', 'lavfi', '-i', 'sine=frequency=440:duration=6',
                        '-filter_complex', '[1:a]volume=0:enable=lt(t\\,2)+gt(t\\,4)[a]',
                        '-map', '0:v', '-map', '[a]', '-c:v', 'libx264', '-preset', 'ultrafast',
                        '-pix_fmt', 'yuv420p', '-c:a', 'aac', src], check=True)
        r = call('cut_silence', {'source': src, 'threshold': 0.02}, sampler); rows.append(r)

        photo = EVID / 'portrait.jpg'
        r = call('remove_background', {'image': str(photo), 'backend': 'grabcut'}, sampler); rows.append(r)
        r2 = call('remove_background', {'image': str(photo), 'backend': 'u2net'}, sampler)
        rows.append(r2)
        if r['ok']:
            cut = local_path(r['result'])
            shutil.copy(cut, EVID / 'cutout_grabcut.png')
        r = call('upscale_image', {'image': str(photo), 'factor': 2}, sampler); rows.append(r)
        if r['ok']:
            up = local_path(r['result'])
            shutil.copy(up, EVID / 'upscaled.png')
        r = call('download_video', {'url': 'https://download.samplelib.com/mp4/sample-5s.mp4',
                                    'max_height': 480}, sampler)
        rows.append(r)

        print('\n%-20s %-5s %8s %10s' % ('tool', 'ok', 'seconds', 'peak MB'))
        for row in rows:
            print('%-20s %-5s %8s %10s %s' % (row['tool'], row['ok'], row['seconds'],
                                              row['peak_mb'], row.get('error', '')[:60]))
        Path('/home/sandbox/mcp_video/evidence/results.json').write_text(
            json.dumps(rows, indent=2, ensure_ascii=False))
    finally:
        sampler.stop_flag = True
        srv.terminate()
        try:
            srv.wait(timeout=10)
        except subprocess.TimeoutExpired:
            srv.kill()


if __name__ == '__main__':
    main()
