#!/usr/bin/env python3
"""ML-VISION360 LCD CPU Temperature Monitor.

Displays CPU/GPU temperature using 7-segment style digits drawn with
pure UYVY rectangles. No Pillow/numpy - uses the proven working path.

Usage: sudo python3 cpu_monitor.py
"""
import usb.core
import usb.util
import struct
import time
import signal
import sys
import os
import datetime

# ── USB constants ──
VID = 0x345F
PID = 0x9132
BULK_EP = 0x04
WIDTH = 800
HEIGHT = 600
CHUNK_SIZE = 1024
PIXFMT_UYVY = 0x2200

running = True


def signal_handler(sig, frame):
    global running
    running = False
    print("\nShutting down...")


signal.signal(signal.SIGINT, signal_handler)
signal.signal(signal.SIGTERM, signal_handler)

# ── HID register access ──


def write_reg(dev, addr, data_bytes):
    buf = bytearray(8)
    buf[0] = 0xA6
    buf[1] = addr & 0xFF
    for i, b in enumerate(data_bytes[:6]):
        buf[2 + i] = b
    dev.ctrl_transfer(0x21, 0x09, 0x0300, 0, bytes(buf), 5000)


def read_reg(dev, addr):
    buf = bytearray(8)
    buf[0] = 0xB5
    buf[1] = (addr >> 8) & 0xFF
    buf[2] = addr & 0xFF
    dev.ctrl_transfer(0x21, 0x09, 0x0300, 0, bytes(buf), 5000)
    resp = dev.ctrl_transfer(0xA1, 0x01, 0x0300, 0, 8, 5000)
    return resp[2] if len(resp) > 2 else None


def power_on(dev):
    write_reg(dev, 0x07, [0x01, 0x02, 0, 0, 0, 0])


def set_resolution(dev):
    write_reg(dev, 0x04, [0, 0, 0, 0, 0, 0])
    read_reg(dev, 0x30)
    read_reg(dev, 0x33)
    read_reg(dev, 0xC620)
    write_reg(dev, 0x03, [0x03, 0, 0, 0, 0, 0])
    write_reg(dev, 0x01, list(struct.pack(">HHH", WIDTH, HEIGHT, PIXFMT_UYVY)))
    write_reg(dev, 0x02, list(struct.pack(">HHH", 0x4200, WIDTH, HEIGHT)))
    write_reg(dev, 0x04, [0x01, 0, 0, 0, 0, 0])
    write_reg(dev, 0x05, [0x01, 0, 0, 0, 0, 0])


# ── USB bulk transfer ──


def rearm_ep(dev):
    buf_off = bytearray(8)
    buf_off[0] = 0xA6
    buf_off[1] = 0x04
    dev.ctrl_transfer(0x21, 0x09, 0x0300, 0, bytes(buf_off), 1000)
    buf_on = bytearray(8)
    buf_on[0] = 0xA6
    buf_on[1] = 0x04
    buf_on[2] = 0x01
    dev.ctrl_transfer(0x21, 0x09, 0x0300, 0, bytes(buf_on), 1000)
    dev.ctrl_transfer(0x02, 0x01, 0x0000, 0x0004, None, 5000)


def send_frame(dev, frame_data):
    offset = 0
    total = len(frame_data)
    while offset < total:
        chunk = frame_data[offset : offset + CHUNK_SIZE]
        try:
            written = dev.write(BULK_EP, chunk, timeout=5000)
            offset += written
        except usb.core.USBError:
            return False
        rearm_ep(dev)
    return True


HDR = struct.pack(">HBHBH", 0xFF00, 0, 0, WIDTH // 16, HEIGHT)
EOF = bytes([0xFF, 0xC0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00])


# ── Color helpers ──


def uyvy(r, g, b):
    """RGB → 4-byte UYVY pair (2 pixels, same color)."""
    y = max(16, min(235, int(16 + 65.481 * r / 255 + 128.553 * g / 255 + 24.966 * b / 255)))
    u = max(16, min(240, int(128 - 37.797 * r / 255 - 74.203 * g / 255 + 112.0 * b / 255)))
    v = max(16, min(240, int(128 + 112.0 * r / 255 - 93.786 * g / 255 - 18.214 * b / 255)))
    return bytes([u, y, v, y])


# Pre-computed colors
BLACK = uyvy(0, 0, 0)
WHITE = uyvy(255, 255, 255)
BLUE = uyvy(60, 120, 255)
GREEN = uyvy(60, 255, 120)
GRAY = uyvy(40, 40, 40)
RED = uyvy(255, 60, 60)
YELLOW = uyvy(255, 200, 50)
CYAN = uyvy(0, 200, 200)


# ── Drawing primitives ──


def fill_rect(buf, x1, y1, x2, y2, color):
    """Fill rectangle in UYVY buffer. x1,x2 aligned to even."""
    x1 = max(0, x1 & ~1)
    x2 = min(WIDTH, x2 & ~1)
    y1 = max(0, y1)
    y2 = min(HEIGHT, y2)
    for row in range(y1, y2):
        for cp in range(x1 // 2, x2 // 2):
            off = (row * (WIDTH // 2) + cp) * 4
            buf[off : off + 4] = color


# ── 7-Segment Digit Renderer ──
#
#  aaaa
# f    b
# f    b
#  gggg
# e    c
# e    c
#  dddd
#

SEGMENTS = {
    0: "abcdef",
    1: "bc",
    2: "abdeg",
    3: "abcdg",
    4: "bcfg",
    5: "acdfg",
    6: "acdefg",
    7: "abc",
    8: "abcdefg",
    9: "abcdfg",
}


def draw_digit(buf, x, y, w, h, t, digit, color):
    """Draw a 7-segment digit at (x,y) with size w×h, segment thickness t."""
    # Segment positions
    if "a" in SEGMENTS[digit]:
        fill_rect(buf, x + t, y, x + w - t, y + t, color)
    if "b" in SEGMENTS[digit]:
        fill_rect(buf, x + w - t, y, x + w, y + h // 2, color)
    if "c" in SEGMENTS[digit]:
        fill_rect(buf, x + w - t, y + h // 2, x + w, y + h, color)
    if "d" in SEGMENTS[digit]:
        fill_rect(buf, x + t, y + h - t, x + w - t, y + h, color)
    if "e" in SEGMENTS[digit]:
        fill_rect(buf, x, y + h // 2, x + t, y + h, color)
    if "f" in SEGMENTS[digit]:
        fill_rect(buf, x, y, x + t, y + h // 2, color)
    if "g" in SEGMENTS[digit]:
        fill_rect(buf, x + t, y + h // 2 - t // 2, x + w - t, y + h // 2 + t // 2, color)


def draw_number(buf, x, y, w, h, t, gap, number, color):
    """Draw a multi-digit integer. Returns total width used."""
    digits = str(number)
    cx = x
    for ch in digits:
        draw_digit(buf, cx, y, w, h, t, int(ch), color)
        cx += w + gap
    return cx - x - gap


def draw_degree_c(buf, x, y, h, t, color):
    """Draw °C symbol after a number."""
    # Small ° circle (just a small square)
    dot_size = t + 4
    fill_rect(buf, x + 4, y, x + 4 + dot_size, y + t, color)  # top
    fill_rect(buf, x + 4, y, x + 4 + t, y + dot_size, color)  # left
    fill_rect(buf, x + 4 + dot_size - t, y, x + 4 + dot_size, y + dot_size, color)  # right
    fill_rect(buf, x + 4, y + dot_size - t, x + 4 + dot_size, y + dot_size, color)  # bottom

    # C letter
    cx = x + dot_size + 12
    cw = int(h * 0.55)
    fill_rect(buf, cx + t, y, cx + cw, y + t, color)  # top
    fill_rect(buf, cx, y, cx + t, y + h, color)  # left
    fill_rect(buf, cx + t, y + h - t, cx + cw, y + h, color)  # bottom
    return cx + cw


# ── Label drawing (blocky letters) ──


def draw_C(buf, x, y, w, h, t, color):
    fill_rect(buf, x + t, y, x + w, y + t, color)
    fill_rect(buf, x, y, x + t, y + h, color)
    fill_rect(buf, x + t, y + h - t, x + w, y + h, color)


def draw_P(buf, x, y, w, h, t, color):
    fill_rect(buf, x, y, x + t, y + h, color)
    fill_rect(buf, x + t, y, x + w, y + t, color)
    fill_rect(buf, x + w - t, y, x + w, y + h // 2, color)
    fill_rect(buf, x + t, y + h // 2 - t // 2, x + w - t, y + h // 2 + t // 2, color)


def draw_U(buf, x, y, w, h, t, color):
    fill_rect(buf, x, y, x + t, y + h, color)
    fill_rect(buf, x + w - t, y, x + w, y + h, color)
    fill_rect(buf, x + t, y + h - t, x + w - t, y + h, color)


def draw_G(buf, x, y, w, h, t, color):
    fill_rect(buf, x + t, y, x + w, y + t, color)
    fill_rect(buf, x, y, x + t, y + h, color)
    fill_rect(buf, x + t, y + h - t, x + w, y + h, color)
    fill_rect(buf, x + w - t, y + h // 2, x + w, y + h, color)
    fill_rect(buf, x + w // 2, y + h // 2 - t // 2, x + w - t, y + h // 2 + t // 2, color)


def draw_label_cpu(buf, x, y, color):
    """Draw 'CPU' label. Each letter: 30w × 36h, thickness 8."""
    w, h, t, gap = 30, 36, 8, 10
    draw_C(buf, x, y, w, h, t, color)
    draw_P(buf, x + w + gap, y, w, h, t, color)
    draw_U(buf, x + 2 * (w + gap), y, w, h, t, color)


def draw_label_gpu(buf, x, y, color):
    """Draw 'GPU' label."""
    w, h, t, gap = 30, 36, 8, 10
    draw_G(buf, x, y, w, h, t, color)
    draw_P(buf, x + w + gap, y, w, h, t, color)
    draw_U(buf, x + 2 * (w + gap), y, w, h, t, color)


# ── Temperature reading ──


def find_hwmon(name):
    base = "/sys/class/hwmon"
    if not os.path.isdir(base):
        return None
    for entry in sorted(os.listdir(base)):
        name_path = os.path.join(base, entry, "name")
        if os.path.exists(name_path):
            with open(name_path) as f:
                if f.read().strip() == name:
                    return os.path.join(base, entry)
    return None


def read_temp(path):
    try:
        with open(path) as f:
            return int(f.read().strip()) / 1000.0
    except (OSError, ValueError):
        return None


# ── Frame builder ──


def build_temp_frame(cpu_temp, gpu_temp):
    """Build complete UYVY frame with temperature display."""
    buf = bytearray(BLACK * (WIDTH // 2) * HEIGHT)

    # ── Layout constants ──
    # Digit size: 70w × 130h, thickness 16, gap 14
    DW, DH, DT, DGAP = 70, 130, 16, 14

    # CPU section
    cpu_int = int(round(cpu_temp)) if cpu_temp is not None else 0

    # "CPU" label centered
    label_w = 3 * 30 + 2 * 10  # 110px
    draw_label_cpu(buf, (WIDTH - label_w) // 2, 20, BLUE)

    # CPU temperature digits centered
    digits_str = str(cpu_int)
    num_digits = len(digits_str)
    # Total width: digits + gap + °C
    total_w = num_digits * (DW + DGAP) - DGAP + 10 + DW  # approx
    start_x = (WIDTH - total_w) // 2
    nx = start_x
    for ch in digits_str:
        draw_digit(buf, nx, 70, DW, DH, DT, int(ch), WHITE)
        nx += DW + DGAP
    draw_degree_c(buf, nx, 70, DH, DT, GRAY)

    # Separator line
    fill_rect(buf, 100, 220, 700, 222, GRAY)

    # GPU section
    if gpu_temp is not None:
        gpu_int = int(round(gpu_temp))

        # "GPU" label
        draw_label_gpu(buf, (WIDTH - label_w) // 2, 240, GREEN)

        # GPU temperature digits (smaller: 50w × 90h, t=12)
        dw2, dh2, dt2, dgap2 = 50, 90, 12, 10
        digits_str2 = str(gpu_int)
        total_w2 = len(digits_str2) * (dw2 + dgap2) - dgap2 + 10 + dw2
        start_x2 = (WIDTH - total_w2) // 2
        nx2 = start_x2
        for ch in digits_str2:
            draw_digit(buf, nx2, 290, dw2, dh2, dt2, int(ch), WHITE)
            nx2 += dw2 + dgap2
        draw_degree_c(buf, nx2, 290, dh2, dt2, GRAY)

    # Separator
    fill_rect(buf, 100, 400, 700, 402, GRAY)

    # Time display at bottom (small digits)
    now = datetime.datetime.now()
    h_val = now.hour
    m_val = now.minute
    tw, th, tt, tgap = 24, 40, 6, 6
    # HH:MM centered
    time_total = 4 * (tw + tgap) + 10 + tgap  # digits + colon + gaps
    tx = (WIDTH - time_total) // 2
    # Hour
    draw_digit(buf, tx, 420, tw, th, tt, h_val // 10, GRAY)
    tx += tw + tgap
    draw_digit(buf, tx, 420, tw, th, tt, h_val % 10, GRAY)
    tx += tw + tgap
    # Colon (two dots)
    fill_rect(buf, tx, 430, tx + 6, 436, GRAY)
    fill_rect(buf, tx, 450, tx + 6, 456, GRAY)
    tx += 6 + tgap
    # Minute
    draw_digit(buf, tx, 420, tw, th, tt, m_val // 10, GRAY)
    tx += tw + tgap
    draw_digit(buf, tx, 420, tw, th, tt, m_val % 10, GRAY)

    return HDR + bytes(buf) + EOF


# ── Main ──


def main():
    print("=== ML-VISION360 CPU Temperature Monitor ===\n")

    # Find sensors
    cpu_hwmon = find_hwmon("k10temp")
    gpu_hwmon = find_hwmon("amdgpu")

    cpu_temp_path = None
    if cpu_hwmon:
        cpu_temp_path = os.path.join(cpu_hwmon, "temp1_input")
        print(f"  CPU: {cpu_temp_path}")
    else:
        cpu_hwmon = find_hwmon("coretemp")
        if cpu_hwmon:
            cpu_temp_path = os.path.join(cpu_hwmon, "temp1_input")
            print(f"  CPU: {cpu_temp_path}")
        else:
            print("  CPU sensor not found!")
            return

    gpu_temp_path = None
    if gpu_hwmon:
        gpu_temp_path = os.path.join(gpu_hwmon, "temp1_input")
        print(f"  GPU: {gpu_temp_path}")

    # Find USB device
    dev = usb.core.find(idVendor=VID, idProduct=PID)
    if not dev:
        print("\n  ERROR: MS9132 not found! Is ms912x module unloaded?")
        return

    # Claim interfaces
    for iface in [0, 3]:
        try:
            if dev.is_kernel_driver_active(iface):
                dev.detach_kernel_driver(iface)
        except Exception:
            pass
        usb.util.claim_interface(dev, iface)
    print("  USB device claimed")

    # Initialize display
    power_on(dev)
    time.sleep(0.1)
    set_resolution(dev)
    time.sleep(0.2)
    print("  Display initialized\n")

    frame_count = 0
    while running:
        cpu_temp = read_temp(cpu_temp_path)
        gpu_temp = read_temp(gpu_temp_path) if gpu_temp_path else None

        t0 = time.time()
        frame = build_temp_frame(cpu_temp, gpu_temp)
        build_time = time.time() - t0

        t1 = time.time()
        ok = send_frame(dev, frame)
        send_time = time.time() - t1

        frame_count += 1
        info = f"CPU:{cpu_temp:.0f}" if cpu_temp else "CPU:--"
        if gpu_temp is not None:
            info += f" GPU:{gpu_temp:.0f}"
        print(f"  [{frame_count}] {info}  build:{build_time:.2f}s send:{send_time:.1f}s", end="\r")

        if not ok:
            print("\n  USB error, reinitializing...")
            try:
                power_on(dev)
                time.sleep(0.1)
                set_resolution(dev)
                time.sleep(0.2)
            except Exception as e:
                print(f"  Reinit failed: {e}")
                time.sleep(2)

    print("\n\nReleasing USB device...")
    usb.util.dispose_resources(dev)
    print("Done.")


if __name__ == "__main__":
    main()
