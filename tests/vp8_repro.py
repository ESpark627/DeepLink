# -*- coding: utf-8 -*-
"""复刻 fake_phone→aiortc 编码→depayload→解码 全链路的 VP8 报错最小复现。"""
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fractions import Fraction

import numpy as np
from aiortc.codecs.vpx import Vp8Encoder, Vp8Decoder, vp8_depayload
from aiortc.jitterbuffer import JitterFrame
from aiortc.mediastreams import VideoFrame, convert_timebase

W, H, FPS = 1280, 720, 30
enc = Vp8Encoder()
dec = Vp8Decoder()

def build_frame(i):
    # 与 fake_phone.ColorTrack 一致：BGR24 移动白块
    img = np.zeros((H, W, 3), dtype=np.uint8)
    x = (i * 12) % (W - 120)
    img[100:340, x:x + 120] = 255
    frame = VideoFrame.from_ndarray(img, format="bgr24")
    frame.pts = i * (90000 // FPS)
    frame.time_base = Fraction(1, 90000)
    return frame

ok_frames = 0
bad = 0
for i in range(90):
    frame = build_frame(i)
    payloads, ts = enc.encode(frame, force_keyframe=(i == 0))
    data = b""
    for p in payloads:
        data += vp8_depayload(p)
    try:
        frames = dec.decode(JitterFrame(data=data, timestamp=ts))
        ok_frames += len(frames)
        if i % 30 == 0:
            print(f"frame {i}: payload_bytes={len(data)} decoded={len(frames)} keyframe={frames[0].key_frame if frames else None}")
    except Exception as e:
        bad += 1
        if bad <= 5:
            print(f"frame {i}: payload_bytes={len(data)} DECODE FAIL: {type(e).__name__} {e}")
print(f"TOTAL: decoded_frames={ok_frames} decode_errors={bad}")
