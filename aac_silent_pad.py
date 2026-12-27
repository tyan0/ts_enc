#!/usr/bin/env python3
import math
import sys

SAMPLING_RATES = [
    96000, 88200, 64000, 48000, 44100, 32000, 24000, 22050,
    16000, 12000, 11025, 8000, -1, -1, -1, -1
]
CRC_POLYNOMIAL = 0x8005
CRC_INIT = 0xFFFF


class BitStream:
    def __init__(self):
        self.buf = bytearray(8192)
        self.len = 0
        self.pos = 0
        self.crc_targets = []

    def setpos(self, pos: int):
        self.pos = pos

    def putbits(self, n: int, x: int) -> int:
        ret = 0
        b = 8 - (self.pos & 0x07)
        i = self.pos >> 3
        while n >= b:
            self.buf[i] &= ~((1 << b) - 1) & 0xFF
            self.buf[i] |= (x >> (n - b)) & ((1 << b) - 1)
            self.pos += b
            ret += b
            n -= b
            i += 1
            b = 8
        if n > 0:
            self.buf[i] &= ~(((1 << n) - 1) << (b - n)) & 0xFF
            self.buf[i] |= (x & ((1 << n) - 1)) << (b - n)
            self.pos += n
            ret += n
        if self.len < self.pos:
            self.len = self.pos
        return ret

    def getbits(self, bits: int) -> int:
        ret = 0
        b = 8 - (self.pos & 0x07)
        i = self.pos >> 3
        while bits >= b:
            ret <<= b
            ret |= self.buf[i] & ((1 << b) - 1)
            self.pos += b
            bits -= b
            i += 1
            b = 8
        if bits > 0:
            ret <<= bits
            ret |= (self.buf[i] >> (b - bits)) & ((1 << bits) - 1)
            self.pos += bits
        return ret

    def clear_crc_target(self):
        self.crc_targets.clear()

    def add_crc_target(self, pos0: int, pos1: int, length: int):
        self.crc_targets.append((pos0, pos1, length))

    def _crc_update(self, x: int, bits: int, crc: int) -> int:
        for _ in range(bits):
            fb = ((x >> (bits - 1)) ^ (crc >> 15)) & 1
            x <<= 1
            crc = (crc << 1) & 0xFFFF
            if fb:
                crc ^= CRC_POLYNOMIAL
        return crc

    def calculate_crc(self) -> int:
        crc = CRC_INIT
        saved_pos = self.pos
        for pos0, pos1, length in self.crc_targets:
            pos2 = pos0 + length
            self.setpos(pos0)
            if pos1 >= pos2:
                for _ in range(length // 32):
                    crc = self._crc_update(self.getbits(32), 32, crc)
                    pos0 += 32
                if pos2 > pos0:
                    crc = self._crc_update(self.getbits(pos2 - pos0), pos2 - pos0, crc)
            else:
                while pos1 > pos0 + 32:
                    crc = self._crc_update(self.getbits(32), 32, crc)
                    pos0 += 32
                if pos1 > pos0:
                    crc = self._crc_update(self.getbits(pos1 - pos0), pos1 - pos0, crc)
                    pos0 = pos1
                while pos2 > pos0 + 32:
                    crc = self._crc_update(0, 32, crc)
                    pos0 += 32
                if pos2 > pos0:
                    crc = self._crc_update(0, pos2 - pos0, crc)
        self.setpos(saved_pos)
        return crc


def _ics_info(bs: BitStream) -> int:
    ret = bs.putbits(1, 0)
    ret += bs.putbits(2, 0)
    ret += bs.putbits(1, 0)
    ret += bs.putbits(6, 0)
    ret += bs.putbits(1, 0)
    return ret


def _individual_channel_stream(bs: BitStream, common_window: int) -> int:
    ret = bs.putbits(8, 100)
    if not common_window:
        ret += _ics_info(bs)
    ret += bs.putbits(1, 0)
    ret += bs.putbits(1, 0)
    ret += bs.putbits(1, 0)
    return ret


def _single_channel_element(bs: BitStream, tag: int) -> int:
    pos0 = bs.pos
    ret = bs.putbits(4, tag)
    ret += _individual_channel_stream(bs, 0)
    bs.add_crc_target(pos0, bs.pos, 192)
    return ret


def _channel_pair_element(bs: BitStream, tag: int) -> int:
    pos0 = bs.pos
    ret = bs.putbits(4, tag)
    ret += bs.putbits(1, 1)
    ret += _ics_info(bs)
    ret += bs.putbits(2, 0)
    ret += _individual_channel_stream(bs, 1)
    pos1 = bs.pos
    ret += _individual_channel_stream(bs, 1)
    bs.add_crc_target(pos0, bs.pos, 192)
    bs.add_crc_target(pos1, bs.pos, 128)
    return ret


def _lfe_channel_element(bs: BitStream, tag: int) -> int:
    pos0 = bs.pos
    ret = bs.putbits(4, tag)
    ret += _individual_channel_stream(bs, 0)
    bs.add_crc_target(pos0, bs.pos, 192)
    return ret
def _raw_data_block(bs: BitStream, ch_cfg: int) -> int:
    ret = 0
    if ch_cfg == 0:
        ret += bs.putbits(3, 0) + _single_channel_element(bs, 0)
        ret += bs.putbits(3, 0) + _single_channel_element(bs, 1)
    elif ch_cfg == 1:
        ret += bs.putbits(3, 0) + _single_channel_element(bs, 0)
    elif ch_cfg == 2:
        ret += bs.putbits(3, 1) + _channel_pair_element(bs, 0)
    elif ch_cfg == 3:
        ret += bs.putbits(3, 0) + _single_channel_element(bs, 0)
        ret += bs.putbits(3, 1) + _channel_pair_element(bs, 0)
    elif ch_cfg == 4:
        ret += bs.putbits(3, 0) + _single_channel_element(bs, 0)
        ret += bs.putbits(3, 1) + _channel_pair_element(bs, 0)
        ret += bs.putbits(3, 0) + _single_channel_element(bs, 1)
    elif ch_cfg == 5:
        ret += bs.putbits(3, 0) + _single_channel_element(bs, 0)
        ret += bs.putbits(3, 1) + _channel_pair_element(bs, 0)
        ret += bs.putbits(3, 1) + _channel_pair_element(bs, 1)
    elif ch_cfg == 6:
        ret += bs.putbits(3, 0) + _single_channel_element(bs, 0)
        ret += bs.putbits(3, 1) + _channel_pair_element(bs, 0)
        ret += bs.putbits(3, 1) + _channel_pair_element(bs, 1)
        ret += bs.putbits(3, 3) + _lfe_channel_element(bs, 0)
    elif ch_cfg == 7:
        ret += bs.putbits(3, 0) + _single_channel_element(bs, 0)
        ret += bs.putbits(3, 1) + _channel_pair_element(bs, 0)
        ret += bs.putbits(3, 1) + _channel_pair_element(bs, 1)
        ret += bs.putbits(3, 1) + _channel_pair_element(bs, 2)
        ret += bs.putbits(3, 3) + _lfe_channel_element(bs, 0)

    ret += bs.putbits(3, 7)
    if bs.len & 7:
        ret += bs.putbits(8 - (bs.len & 7), 0)
    return ret


def build_silent_adts_frame(ref_header: bytes) -> bytes:
    bs = BitStream()
    prot_abs = ref_header[1] & 0x01
    ch_cfg = ((ref_header[2] & 0x01) << 2) | (ref_header[3] >> 6)
    num_blk = ref_header[6] & 0x03

    fixed_28 = (ref_header[0] << 20) | (ref_header[1] << 12) | (ref_header[2] << 4) | (ref_header[3] >> 4)
    ret = bs.putbits(28, fixed_28)
    ret += bs.putbits(2, 0)
    pos_len = bs.pos
    ret += bs.putbits(13, 0)
    ret += bs.putbits(11, 0x7FF)
    ret += bs.putbits(2, num_blk)

    if num_blk == 0:
        bs.clear_crc_target()
        bs.add_crc_target(0, bs.pos, ret)
        pos_crc = bs.pos
        if prot_abs == 0:
            ret += bs.putbits(16, 0)
        ret += _raw_data_block(bs, ch_cfg)
        bs.setpos(pos_len)
        bs.putbits(13, ret >> 3)
        if prot_abs == 0:
            bs.setpos(pos_crc)
            bs.putbits(16, bs.calculate_crc())
    else:
        pos_pos = bs.pos
        if prot_abs == 0:
            for _ in range(1, num_blk + 1):
                ret += bs.putbits(16, 0)
            ret += bs.putbits(16, 0)
        blk_pos = []
        for _ in range(num_blk + 1):
            blk_pos.append(bs.pos >> 3)
            bs.clear_crc_target()
            ret += _raw_data_block(bs, ch_cfg)
            if prot_abs == 0:
                ret += bs.putbits(16, bs.calculate_crc())
        bs.setpos(pos_len)
        bs.putbits(13, ret >> 3)
        if prot_abs == 0:
            bs.setpos(pos_pos)
            for i in range(1, num_blk + 1):
                bs.putbits(16, blk_pos[i] - blk_pos[0])
            bs.clear_crc_target()
            bs.add_crc_target(0, bs.pos, bs.pos)
            bs.putbits(16, bs.calculate_crc())

    return bytes(bs.buf[: (ret >> 3)])


def parse_adts_frames(raw_data: bytes):
    frames = []
    pos = 0
    total = len(raw_data)
    while pos + 7 <= total:
        if raw_data[pos] == 0xFF and (raw_data[pos + 1] & 0xF6) == 0xF0:
            flen = ((raw_data[pos + 3] & 0x03) << 11) | (raw_data[pos + 4] << 3) | (raw_data[pos + 5] >> 5)
            sr = SAMPLING_RATES[(raw_data[pos + 2] >> 2) & 0x0F]
            if flen >= 7 and sr > 0 and pos + flen <= total:
                ok_next = (pos + flen == total) or (
                    pos + flen + 2 <= total
                    and raw_data[pos + flen] == 0xFF
                    and (raw_data[pos + flen + 1] & 0xF6) == 0xF0
                )
                if ok_next:
                    frames.append((raw_data[pos : pos + flen], sr))
                    pos += flen
                    continue
        pos += 1
    return frames


def process_aac_with_trim(raw_path: str, out_path: str, delay_sec: float, ranges: list):
    with open(raw_path, "rb") as f:
        raw_data = f.read()

    frames = parse_adts_frames(raw_data)
    if not frames:
        raise RuntimeError(f"有効なADTSフレームがありません: {raw_path}")

    ref_idx = min(1, len(frames) - 1)
    ref_header = frames[ref_idx][0][:9]
    sr = frames[ref_idx][1]
    silent_frame = build_silent_adts_frame(ref_header)
    frames[0] = (silent_frame, sr)

    aac_fps = sr / 1024.0
    total_f = len(frames)
    delay_f = delay_sec * aac_fps

    out_chunks = bytearray()
    err_sum = 0.0
    written = 0

    for s_sec, e_sec in ranges:
        ex_s = (s_sec * aac_fps) - delay_f
        ex_e = (e_sec * aac_fps) - delay_f
        s_idx = math.floor(ex_s + err_sum + 0.5)
        err_sum -= s_idx - ex_s
        e_idx = math.floor(ex_e - err_sum + 0.5)
        err_sum += e_idx - ex_e

        if e_idx <= s_idx:
            continue
        if s_idx < 0:
            cnt = min(e_idx, 0) - s_idx
            out_chunks.extend(silent_frame * cnt)
            written += cnt
            s_idx = 0
        if e_idx <= 0:
            continue

        c_end = min(e_idx, total_f)
        if s_idx < c_end:
            for idx in range(s_idx, c_end):
                out_chunks.extend(frames[idx][0])
            written += c_end - s_idx

        if e_idx > total_f:
            t_cnt = e_idx - max(s_idx, total_f)
            out_chunks.extend(silent_frame * t_cnt)
            written += t_cnt

    with open(out_path, "wb") as f:
        f.write(out_chunks)

    print(f"[aac_silent_pad] {out_path}: {written} frames (sr={sr}Hz, delay={delay_sec:.3f}s)", file=sys.stderr)


if __name__ == "__main__":
    if len(sys.argv) < 5:
        print("Usage: aac_silent_pad.py <raw.aac> <out.aac> <delay_sec> s1:e1 ...", file=sys.stderr)
        sys.exit(1)
    r_list = [(float(a.split(":")[0]), float(a.split(":")[1])) for a in sys.argv[4:]]
    process_aac_with_trim(sys.argv[1], sys.argv[2], float(sys.argv[3]), r_list)
