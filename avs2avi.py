#!/usr/bin/env python3
import glob
import os
import re
import subprocess
import sys

# === 設定項目 ===
OUTPUT_EXT = ".avi"           # 出力コンテナの拡張子（例: ".mp4", ".mkv", ".avi"）
APPEND_RESOLUTION = False     # True にすると basename の後ろに "-1440x1080" のように解像度を付与
OUTPUT_SUFFIX = "-CRF23-aac"  # basename(および解像度)のさらに後ろに付ける任意の文字列（例: "_av1"）
PROBE_SECONDS = 60            # 副音声などを探すために先頭から解析する秒数
MANUAL_OFFSET = 0             # 手動微調整用オフセット（通常は 0）
FPS_30 = 30000 / 1001
IVTC_FILTER = "fieldmatch,yadif=deint=interlaced,decimate,fps=24000/1001,scale=1280:720,hqdn3d=1.5:3:4:4"
VIDEO_ENC = "-c:v h264_nvenc -preset p7 -tune hq -rc vbr -cq 23 -b:v 0 -aspect 16:9"
# ================

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
AAC_PAD_SCRIPT = os.path.join(SCRIPT_DIR, "aac_silent_pad.py")

def get_stream_start_time(filepath, stream_specifier):
    cmd = [
        "ffprobe", "-v", "error",
        "-analyzeduration", f"{PROBE_SECONDS}M",
        "-probesize", f"{PROBE_SECONDS}M",
        "-select_streams", stream_specifier,
        "-show_entries", "stream=start_time",
        "-of", "default=noprint_wrappers=1:nokey=1",
        filepath
    ]
    res = subprocess.check_output(cmd, text=True).strip()
    return float(res.splitlines()[0]) if res else 0.0

def get_valid_audio_streams(filepath):
    """
    本編映像(v:0)が属するProgram内の音声ストリームだけを対象とし、
    実際に有効なチャンネル数(channels > 0)と音声パケットが存在するものの
    (音声相対インデックス, start_time) のリストを返す。
    """
    # 1. 全音声ストリームの index と channels, start_time を取得（-map 0:a:<a_idx> のインデックス特定用）
    cmd_all = [
        "ffprobe", "-v", "error",
        "-analyzeduration", f"{PROBE_SECONDS}M",
        "-probesize", f"{PROBE_SECONDS}M",
        "-select_streams", "a",
        "-show_entries", "stream=index,channels,start_time",
        "-of", "csv=p=0",
        filepath
    ]
    res_all = subprocess.check_output(cmd_all, text=True).strip()
    if not res_all:
        return []

    all_audio_map = {}
    for a_idx, line in enumerate(res_all.splitlines()):
        parts = line.split(",")
        try:
            s_index = int(parts[0])
            channels = int(parts[1]) if len(parts) > 1 and parts[1] else 0
            start_t = float(parts[2]) if len(parts) > 2 and parts[2] else 0.0
        except ValueError:
            continue
        all_audio_map[s_index] = (a_idx, channels, start_t)

    # 2. 本編映像(v:0)が属する Program ID を特定する
    cmd_prog = [
        "ffprobe", "-v", "error",
        "-analyzeduration", f"{PROBE_SECONDS}M",
        "-probesize", f"{PROBE_SECONDS}M",
        "-show_entries", "program=program_id:program_stream=index,codec_type",
        "-of", "default=noprint_wrappers=1",
        filepath
    ]
    prog_lines = subprocess.check_output(cmd_prog, text=True).strip().splitlines()

    main_prog_audio_indices = []
    cur_prog_streams = []
    has_video = False
    cur_s_idx = None

    for line in prog_lines:
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k == "program_id":
            if has_video and cur_prog_streams:
                main_prog_audio_indices = cur_prog_streams
                break
            cur_prog_streams = []
            has_video = False
            cur_s_idx = None
        elif k == "index":
            try:
                cur_s_idx = int(v)
            except ValueError:
                cur_s_idx = None
        elif k == "codec_type":
            if v == "video":
                has_video = True
            elif v == "audio" and cur_s_idx is not None:
                cur_prog_streams.append(cur_s_idx)

    if not main_prog_audio_indices and has_video and cur_prog_streams:
        main_prog_audio_indices = cur_prog_streams

    # 対象となる stream index の候補（Program特定できた場合はそのProgram内のみ）
    target_indices = main_prog_audio_indices if main_prog_audio_indices else list(all_audio_map.keys())

    valid_streams = []
    for s_idx in target_indices:
        if s_idx not in all_audio_map:
            continue
        a_idx, channels, start_t = all_audio_map[s_idx]
        if channels <= 0:
            continue

        # 3. 実際に有効な音声パケットが流れているか（空の幽霊ストリームでないか）先頭60秒間で1パケット確認
        cmd_chk = [
            "ffprobe", "-v", "error",
            "-analyzeduration", f"{PROBE_SECONDS}M",
            "-probesize", f"{PROBE_SECONDS}M",
            "-select_streams", f"a:{a_idx}",
            "-read_intervals", f"%+{PROBE_SECONDS}",
            "-show_entries", "packet=size",
            "-of", "csv=p=0",
            filepath
        ]
        chk_out = subprocess.check_output(cmd_chk, text=True).strip()
        if any(line.strip().isdigit() and int(line.strip()) > 0 for line in chk_out.splitlines()[:5]):
            valid_streams.append((a_idx, start_t))

    return valid_streams

def find_dgindex_main_aac(base_path):
    pattern = glob.escape(base_path) + "*DELAY *ms.aac"
    candidates = sorted(glob.glob(pattern))
    for path in candidates:
        m = re.search(r"DELAY\s+([+-]?\d+)ms\.aac$", path, re.IGNORECASE)
        if m:
            delay_ms = int(m.group(1))
            return path, delay_ms / 1000.0
    return None, None

def detect_video_info(ts_filepath, d2v_filepath=None):
    # 1. デコード可能な最初の正常フレームの pts_time と width, height を取得
    cmd_frm = [
        "ffprobe", "-v", "error",
        "-fflags", "+discardcorrupt",
        "-select_streams", "v:0",
        "-read_intervals", "%+5",
        "-show_entries", "frame=pts_time,pkt_pts_time,width,height",
        "-of", "default=noprint_wrappers=1",
        ts_filepath
    ]
    frm_lines = subprocess.check_output(cmd_frm, text=True).strip().splitlines()

    valid_first_pts = None
    cur_pts = None
    cur_w = 0
    cur_h = 0

    for line in frm_lines:
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k in ("pts_time", "pkt_pts_time"):
            try:
                cur_pts = float(v)
            except ValueError:
                cur_pts = None
        elif k == "width":
            try:
                cur_w = int(v)
            except ValueError:
                cur_w = 0
        elif k == "height":
            try:
                cur_h = int(v)
            except ValueError:
                cur_h = 0
            if cur_w > 0 and cur_h > 0 and cur_pts is not None:
                valid_first_pts = cur_pts
                break

    if valid_first_pts is None:
        valid_first_pts = get_stream_start_time(ts_filepath, "v:0")

    # 2. パケット一覧を取得（pts_time, pos, flags）
    cmd_pkt = [
        "ffprobe", "-v", "error",
        "-select_streams", "v:0",
        "-read_intervals", "%+5",
        "-show_entries", "packet=pts_time,pos,flags",
        "-of", "default=noprint_wrappers=1",
        ts_filepath
    ]
    pkt_lines = subprocess.check_output(cmd_pkt, text=True).strip().splitlines()

    packets = []
    first_key_pts = None
    first_key_pos = None
    p_pts = None
    p_pos = None

    for line in pkt_lines:
        if "=" not in line:
            continue
        k, v = line.split("=", 1)
        if k == "pts_time":
            try:
                p_pts = float(v)
            except ValueError:
                p_pts = None
        elif k == "pos":
            try:
                p_pos = int(v)
            except ValueError:
                p_pos = None
        elif k == "flags":
            if p_pts is not None:
                if p_pts >= valid_first_pts - 0.15:
                    packets.append((p_pts, p_pos, v))
                    if first_key_pts is None and "K" in v and p_pts >= valid_first_pts - 0.1:
                        first_key_pts = p_pts
                        first_key_pos = p_pos
            p_pts = None
            p_pos = None

    if first_key_pts is None or first_key_pos is None:
        return valid_first_pts, 0, cur_w, cur_h

    if d2v_filepath and os.path.exists(d2v_filepath):
        with open(d2v_filepath, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if re.match(r"^(800|900|d00)\s+\d+\s+\d+\s+\d+", line, re.IGNORECASE):
                    cols = line.split()
                    d2v_start_pos = int(cols[3])
                    if d2v_start_pos <= first_key_pos:
                        diff = sum(
                            1 for pts, pos, _ in packets
                            if pos is not None and pos >= d2v_start_pos and pts < first_key_pts - 1e-6
                        )
                        return valid_first_pts, -diff, cur_w, cur_h
                    else:
                        diff = sum(
                            1 for pts, pos, _ in packets
                            if pos is not None and first_key_pos <= pos < d2v_start_pos
                        )
                        return valid_first_pts, diff, cur_w, cur_h

    open_gop_bframes = sum(
        1 for pts, pos, _ in packets
        if pos is not None and pos > first_key_pos and pts < first_key_pts - 1e-6
    )
    return valid_first_pts, -open_gop_bframes, cur_w, cur_h
if len(sys.argv) < 2:
    print(f"使い方: python3 avs2ffmpeg_30to24_acopy.py <カット.avs> [出力動画{OUTPUT_EXT}] | sh", file=sys.stderr)
    sys.exit(1)

avs_path = sys.argv[1]
base_path, _ = os.path.splitext(avs_path)
input_video = base_path + ".ts"
d2v_path = base_path + ".d2v"

if not os.path.exists(input_video):
    print(f"エラー: 入力ファイルが見つかりません: {input_video}", file=sys.stderr)
    sys.exit(1)

v_start, auto_offset, vid_w, vid_h = detect_video_info(input_video, d2v_path)
frame_offset = auto_offset + MANUAL_OFFSET

ext = OUTPUT_EXT if OUTPUT_EXT.startswith(".") else "." + OUTPUT_EXT
if len(sys.argv) >= 3:
    output_video = sys.argv[2]
else:
    res_tag = f"-{vid_w}x{vid_h}" if (APPEND_RESOLUTION and vid_w > 0 and vid_h > 0) else ""
    output_video = f"{base_path}{res_tag}{OUTPUT_SUFFIX}{ext}"

_, final_ext = os.path.splitext(output_video)
final_ext = final_ext.lower() if final_ext else ext.lower()
tmp_video_file = f"tmp_video{final_ext}"

audio_streams = get_valid_audio_streams(input_video)

if not audio_streams:
    print("エラー: 有効な音声ストリームが見つかりませんでした。", file=sys.stderr)
    sys.exit(1)

dg_aac_path, dg_delay_sec = find_dgindex_main_aac(base_path)

with open(avs_path, "r", encoding="utf-8", errors="ignore") as f:
    raw_text = f.read()
    raw_text = re.sub(r"/\*.*?\*/", "", raw_text, flags=re.DOTALL)

    cleaned_lines = []
    in_comment_continuation = False
    for line in raw_text.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("#"):
            in_comment_continuation = True
            continue
        if in_comment_continuation and stripped.startswith("\\"):
            continue
        in_comment_continuation = False
        cleaned_lines.append(re.sub(r"#.*$", "", line))

    content = "\n".join(cleaned_lines)

raw_trims = re.findall(r"trim\s*\(\s*(\d+)\s*,\s*(\d+)\s*\)", content, re.IGNORECASE)

if not raw_trims:
    print("エラー: .avs ファイル内に Trim(開始, 終了) が見つかりませんでした。", file=sys.stderr)
    sys.exit(1)

n = len(raw_trims)
probe_opts = f"-fflags +discardcorrupt -analyzeduration {PROBE_SECONDS}M -probesize {PROBE_SECONDS}M"

v_filters = []
v_concat = []
trim_sec_args = []

split_outs = "".join([f"[sp{i}]" for i in range(n)])
v_filters.append(f"[0:v:0]setpts=PTS-STARTPTS,fps=30000/1001,split={n}{split_outs}")

for i, (start_str, end_str) in enumerate(raw_trims):
    start_f = max(0, int(start_str) + frame_offset)
    end_f = max(0, int(end_str) + 1 + frame_offset)
    s_sec = start_f / FPS_30
    e_sec = end_f / FPS_30
    v_filters.append(f"[sp{i}]trim=start={s_sec:.6f}:end={e_sec:.6f},setpts=PTS-STARTPTS[v{i}]")
    v_concat.append(f"[v{i}]")
    trim_sec_args.append(f"{s_sec:.6f}:{e_sec:.6f}")

v_filter_complex = (
    ";".join(v_filters)
    + f";{''.join(v_concat)}concat=n={n}:v=1:a=0[concat_v];[concat_v]{IVTC_FILTER}[outv]"
)

out_lines = [
    "set -e",
    f"# 入力: {input_video} -> 出力: {output_video}",
    f"# フレーム補正: {frame_offset}f, 検出音声トラック数: {len(audio_streams)}, 区間数: {n}",
    "",
    "# 1. Video encode",
    f'ffmpeg -nostdin -y {probe_opts} -i "{input_video}" -filter_complex "{v_filter_complex}" -map "[outv]" -an {VIDEO_ENC} "{tmp_video_file}"',
    "",
]

m4a_audio_files = []

for track_num, (a_idx, a_start) in enumerate(audio_streams):
    edited_aac = f"tmp_edited_a{track_num}.aac"
    wrapped_m4a = f"tmp_audio_a{track_num}.m4a"
    m4a_audio_files.append(wrapped_m4a)

    if track_num == 0 and dg_aac_path is not None:
        out_lines.append(f"# 2-0. Main audio from DGIndex AAC ({os.path.basename(dg_aac_path)}, delay={dg_delay_sec*1000:.1f}ms)")
        out_lines.append(
            f'python3 "{AAC_PAD_SCRIPT}" "{dg_aac_path}" "{edited_aac}" {dg_delay_sec:.6f} {" ".join(trim_sec_args)}'
        )
    else:
        delay_sec = a_start - v_start
        raw_aac = f"tmp_raw_a{track_num}.aac"
        out_lines.append(f"# 2-{track_num}. Audio track {track_num} from TS (0:a:{a_idx}, delay={delay_sec*1000:.1f}ms)")
        out_lines.append(
            f'ffmpeg -nostdin -y -v error {probe_opts} -i "{input_video}" -map 0:a:{a_idx} -vn -c:a copy "{raw_aac}"'
        )
        out_lines.append(
            f'python3 "{AAC_PAD_SCRIPT}" "{raw_aac}" "{edited_aac}" {delay_sec:.6f} {" ".join(trim_sec_args)}'
        )

    out_lines.append(
        f'ffmpeg -nostdin -y -v error -i "{edited_aac}" -c:a copy "{wrapped_m4a}"'
    )
    out_lines.append("")

mux_inputs = f'-i "{tmp_video_file}" ' + ' '.join([f'-i "{f}"' for f in m4a_audio_files])
mux_maps = '-map 0:v ' + ' '.join([f'-map {idx+1}:a' for idx in range(len(m4a_audio_files))])
mux_flags = "-movflags +faststart " if final_ext in (".mp4", ".m4v", ".mov") else ""

out_lines.extend([
    "# 3. Mux and cleanup",
    f'ffmpeg -nostdin -y {mux_inputs} {mux_maps} -c copy {mux_flags}"{output_video}"',
    f'rm -f "{tmp_video_file}" tmp_raw_a*.aac tmp_edited_a*.aac tmp_audio_a*.m4a',
])

main_src_msg = f"DGIndex AAC ({dg_delay_sec*1000:.0f}ms)" if dg_aac_path else "TS直接抽出"
print(
    f"実行開始: {input_video} -> {output_video}（区間数: {n}, フレーム補正: {frame_offset}f, 主音声: {main_src_msg}, 全音声トラック数: {len(audio_streams)}）",
    file=sys.stderr,
)
print("\n".join(out_lines))
