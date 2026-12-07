"""Test two-step subtitle encoding"""
import sys, os, subprocess, re
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config
from modules.video_composer import VideoComposer
from modules.video_composer import _build_srt_content

# Use existing data
texts = {}
for lc in ['zh']:
    txt_path = os.path.join(config.TEXT_DIR, f'端午节_{lc}.txt')
    if os.path.exists(txt_path):
        with open(txt_path, 'r', encoding='utf-8') as f:
            texts[lc] = f.read()

audio_paths = {}
for lc in ['zh']:
    ap = os.path.join(config.AUDIO_DIR, f'端午节_{lc}.mp3')
    if os.path.exists(ap):
        audio_paths[lc] = ap

img_dir = config.IMAGE_DIR
existing = [os.path.join(img_dir, f) for f in os.listdir(img_dir) if f.endswith('.png')]
image_paths = existing[:3]

print("Generating video with two-step subtitle encoding...")
vc = VideoComposer()
result = vc.compose_all('端午节_subv2', texts, image_paths, audio_paths)

if result:
    path = result[0]
    size_mb = os.path.getsize(path) / (1024*1024)
    print(f'Video: {os.path.basename(path)} ({size_mb:.1f} MB)')

    # Verify MOOV position
    ffmpeg_bin = 'D:/Python/Lib/site-packages/imageio_ffmpeg/binaries/ffmpeg-win-x86_64-v7.1.exe'
    r = subprocess.run([ffmpeg_bin, '-v', 'trace', '-i', path],
                       capture_output=True, text=True, timeout=10)

    moov = re.search(r"type:'moov' parent:'root' sz:\s*\d+\s+(\d+)", r.stderr)
    mdat = re.search(r"type:'mdat' parent:'root' sz:\s*\d+\s+(\d+)", r.stderr)
    moov_pos = int(moov.group(1)) if moov else -1
    mdat_pos = int(mdat.group(1)) if mdat else -1
    print(f'MOOV@{moov_pos} MDAT@{mdat_pos} faststart={"OK" if moov_pos < mdat_pos else "FAIL"}')

    # Check for subtitle-related info in trace
    has_sub = 'subtitles' in r.stderr.lower() or 'subtitle' in r.stderr.lower()
    print(f'Subtitle filter trace: {"FOUND" if has_sub else "NOT FOUND"}')
else:
    print("FAILED")
