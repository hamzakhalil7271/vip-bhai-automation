"""Cartoon voice styling with ffmpeg: pitch up (asetrate) then fix speed (atempo).
usage: python voicefx.py episode.json in_dir out_dir"""
import sys, json, os, subprocess
BASE = {'vip': (1.12, 1.04), 'girl': (1.17, 1.06)}
MOOD = {'panic': (1.38, 1.12), 'shout': (1.24, 1.06), 'laugh': (1.22, 1.04), 'cool': (0.96, 0.97)}
def main(epf, ind, outd):
    ep = json.load(open(epf, encoding='utf-8')); os.makedirs(outd, exist_ok=True)
    for b in ep['beats']:
        if 'line' not in b: continue
        p, t = MOOD.get(b.get('voice'), BASE[b['who']])
        fp = (f"asetrate=24000*{p},aresample=44100,atempo={t/p:.4f},"
              "equalizer=f=3000:t=q:w=1:g=3,acompressor=threshold=-18dB:ratio=3,volume=1.4")
        i = f"{b['line']:02d}"
        subprocess.run(['ffmpeg', '-y', '-v', 'error', '-i', os.path.join(ind, f'l{i}.mp3'), '-af', fp, os.path.join(outd, f'l{i}.mp3')], check=True)
    print('fx ok')
if __name__ == '__main__': main(*sys.argv[1:4])
