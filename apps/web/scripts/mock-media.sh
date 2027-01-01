#!/bin/sh
# Generates a 60 s synthetic H.264 clip as 2 s MPEG-TS HLS segments for mock mode.
# Needs ffmpeg. Output goes to mock/media/ (ignored by git).
set -eu
cd "$(dirname "$0")/.."
command -v ffmpeg >/dev/null || { echo "ffmpeg is required" >&2; exit 1; }
mkdir -p mock/media
rm -f mock/media/seg*.mpegts
rm -f mock/media/live.mp4
rm -f mock/media/live-hd.mp4
ffmpeg -hide_banner -loglevel error -y \
  -f lavfi -i "testsrc2=size=640x360:rate=15,drawtext=text='mock %{pts\:hms}':x=12:y=12:fontsize=28:fontcolor=white:box=1:boxcolor=black@0.5" \
  -t 60 -c:v libx264 -preset veryfast -pix_fmt yuv420p -g 30 -keyint_min 30 -sc_threshold 0 \
  -f hls -hls_time 2 -hls_list_size 0 -hls_flags independent_segments \
  -hls_segment_filename mock/media/seg%d.mpegts mock/media/clip.m3u8 \
|| ffmpeg -hide_banner -loglevel error -y \
  -f lavfi -i "testsrc2=size=640x360:rate=15" \
  -t 60 -c:v libx264 -preset veryfast -pix_fmt yuv420p -g 30 -keyint_min 30 -sc_threshold 0 \
  -f hls -hls_time 2 -hls_list_size 0 -hls_flags independent_segments \
  -hls_segment_filename mock/media/seg%d.mpegts mock/media/clip.m3u8
ffmpeg -hide_banner -loglevel error -y \
  -f lavfi -i "testsrc2=size=640x360:rate=15" \
  -f lavfi -i anullsrc=channel_layout=stereo:sample_rate=48000 -t 60 \
  -map 0:v:0 -map 1:a:0 -c:v libx264 -preset veryfast -pix_fmt yuv420p \
  -g 30 -keyint_min 30 -sc_threshold 0 -c:a aac -b:a 64k \
  -movflags +frag_keyframe+empty_moov+default_base_moof -f mp4 mock/media/live.mp4
ffmpeg -hide_banner -loglevel error -y \
  -f lavfi -i "testsrc2=size=1280x720:rate=15" \
  -f lavfi -i anullsrc=channel_layout=stereo:sample_rate=48000 -t 60 \
  -map 0:v:0 -map 1:a:0 -c:v libx264 -preset veryfast -pix_fmt yuv420p \
  -g 30 -keyint_min 30 -sc_threshold 0 -c:a aac -b:a 64k \
  -movflags +frag_keyframe+empty_moov+default_base_moof -f mp4 mock/media/live-hd.mp4
echo "mock media ready: $(ls mock/media/seg*.mpegts | wc -l) segments"
