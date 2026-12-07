"""Test subtitle rendering - check if subtitles filter works with concat"""
import subprocess, os, sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config

ffmpeg = 'D:/Python/Lib/site-packages/imageio_ffmpeg/binaries/ffmpeg-win-x86_64-v7.1.exe'

# Prepare
img_dir = config.IMAGE_DIR
imgs = [os.path.join(img_dir, f) for f in sorted(os.listdir(img_dir)) if f.endswith('.png')][:2]
imgs_safe = [p.replace('\\', '/') for p in imgs]

audio_path = os.path.join(config.AUDIO_DIR, '端午节_zh.mp3')
text_path = os.path.join(config.TEXT_DIR, '端午节_zh.txt')

with open(text_path, 'r', encoding='utf-8') as f:
    script = f.read()

from modules.subtitle_generator import split_text, calculate_timeline
from modules.video_composer import _build_srt_content

srt_content = _build_srt_content(script, 'zh', 15.3)
srt_path = os.path.join(config.OUTPUT_DIR, '_test_subs.srt')
with open(srt_path, 'w', encoding='utf-8') as f:
    f.write(srt_content)
print(f'SRT: {len(srt_content)} chars')

# Build concat
concat_lines = []
for sp in imgs_safe:
    concat_lines.append("file '%s'" % sp)
    concat_lines.append('duration 4')
concat_path = os.path.join(config.OUTPUT_DIR, '_test_concat2.txt')
with open(concat_path, 'w', encoding='utf-8') as f:
    f.write('\n'.join(concat_lines))

# Ensure font
import shutil
fonts_dir = os.path.join(config.OUTPUT_DIR, 'fonts')
os.makedirs(fonts_dir, exist_ok=True)
font_dst = os.path.join(fonts_dir, 'msyh.ttc')
if not os.path.exists(font_dst):
    shutil.copy2('C:/Windows/Fonts/msyh.ttc', font_dst)

# Test with subtitles
output_path = os.path.join(config.OUTPUT_DIR, '_test_withsub.mp4')
sub_filter = (
    "subtitles=_test_subs.srt:fontsdir=fonts:"
    "force_style='FontName=Microsoft YaHei,FontSize=26,"
    "PrimaryColour=&H00FFFFFF,OutlineColour=&H00000000,"
    "Outline=1,Alignment=2,MarginV=12'"
)
vf = "%s,scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,setsar=1" % sub_filter

cmd = [
    ffmpeg, '-y',
    '-f', 'concat', '-safe', '0', '-i', concat_path,
    '-i', audio_path,
    '-vf', vf,
    '-preset', 'ultrafast', '-crf', '28', '-r', '24',
    '-c:a', 'aac', '-b:a', '128k',
    '-shortest', '-pix_fmt', 'yuv420p',
    output_path,
]
print('Running ffmpeg with subtitles...')
r = subprocess.run(cmd, capture_output=True, text=True, timeout=120, cwd=config.OUTPUT_DIR)
print('RC:', r.returncode)
if r.returncode != 0:
    print('STDERR (last 300 chars):')
    print(r.stderr[-300:])
else:
    print('SUCCESS: %.1f MB' % (os.path.getsize(output_path)/(1024*1024)))

    # Extract frame at 8s
    frame_path = os.path.join(config.OUTPUT_DIR, '_frame_withsub.png')
    subprocess.run([ffmpeg, '-v', 'error', '-ss', '8', '-i', output_path,
                    '-vframes', '1', frame_path, '-y'],
                   capture_output=True, timeout=10)
    print('Frame extracted to _frame_withsub.png')

# Cleanup
for f in [srt_path, concat_path]:
    if os.path.exists(f):
        os.remove(f)
