#!/usr/bin/env python3
"""Send a static image to the MS9132 LCD panel.

Designed for the Mars Gaming ML-VISION360 AIO cooler (480x480 LCD).
Sends an image continuously to keep it displayed (the chip has a timeout
that reverts to a built-in "Welcome" screen).

Usage:
    sudo python3 send_image.py <image_path> [--size 250] [--rotate 0]
    sudo python3 send_image.py /path/to/logo.png --size 250 --rotate 180

Requirements:
    pip install pyusb numpy pillow
"""

import usb.core
import usb.util
import struct
import time
import signal
import sys
import argparse
import numpy as np
from PIL import Image

# MS9132 USB constants
VID = 0x345F
PID = 0x9132
BULK_EP = 0x04
CHUNK_SIZE = 1024

# Frame buffer resolution (800x600 mode 0x4200)
FRAME_W = 800
FRAME_H = 600

# Panel visible area center in frame coordinates
# These values were determined empirically for the ML-VISION360 480x480 panel
VISIBLE_CENTER_X = 635
VISIBLE_CENTER_Y = 250

running = True


def signal_handler(sig, frame):
    global running
    running = False


signal.signal(signal.SIGINT, signal_handler)
signal.signal(signal.SIGTERM, signal_handler)


def write_register(dev, addr, data):
    """Write up to 6 bytes to an 8-bit register address via HID SET_REPORT."""
    buf = bytearray(8)
    buf[0] = 0xA6
    buf[1] = addr & 0xFF
    for i, b in enumerate(data[:6]):
        buf[2 + i] = b
    dev.ctrl_transfer(0x21, 0x09, 0x0300, 0, bytes(buf), 5000)


def read_register(dev, addr):
    """Read a single byte from a 16-bit register address via HID."""
    buf = bytearray(8)
    buf[0] = 0xB5
    buf[1] = (addr >> 8) & 0xFF
    buf[2] = addr & 0xFF
    dev.ctrl_transfer(0x21, 0x09, 0x0300, 0, bytes(buf), 5000)
    r = dev.ctrl_transfer(0xA1, 0x01, 0x0300, 0, 8, 5000)
    return r[3] if len(r) > 3 else None


def rearm_endpoint(dev):
    """Re-arm the bulk OUT endpoint for USB 2.0 transfers.

    The MS9132 has a 2-packet FIFO that NAKs after filling.
    This 3-step sequence resets it:
    1. Write reg 0x04 = 0 (disable bulk gate)
    2. Write reg 0x04 = 1 (re-enable bulk gate)
    3. CLEAR_FEATURE(ENDPOINT_HALT) on EP 0x04
    """
    buf = bytearray(8)
    buf[0] = 0xA6
    buf[1] = 0x04
    dev.ctrl_transfer(0x21, 0x09, 0x0300, 0, bytes(buf), 1000)

    buf2 = bytearray(8)
    buf2[0] = 0xA6
    buf2[1] = 0x04
    buf2[2] = 0x01
    dev.ctrl_transfer(0x21, 0x09, 0x0300, 0, bytes(buf2), 1000)

    dev.ctrl_transfer(0x02, 0x01, 0x0000, 0x0004, None, 5000)


def send_frame(dev, data):
    """Send a complete frame in 1024-byte chunks with rearm after each."""
    offset = 0
    while offset < len(data):
        chunk = data[offset:offset + CHUNK_SIZE]
        try:
            offset += dev.write(BULK_EP, chunk, timeout=5000)
        except usb.core.USBError:
            return False
        rearm_endpoint(dev)
    return True


def rgb_to_uyvy(img):
    """Convert a PIL RGB image to UYVY 4:2:2 byte buffer (BT.601 limited range)."""
    rgb = np.array(img, dtype=np.float32)
    r, g, b = rgb[:, :, 0], rgb[:, :, 1], rgb[:, :, 2]

    y = np.clip(
        16 + 65.481 * r / 255 + 128.553 * g / 255 + 24.966 * b / 255,
        16, 235
    ).astype(np.uint8)
    u = np.clip(
        128 - 37.797 * r / 255 - 74.203 * g / 255 + 112.0 * b / 255,
        16, 240
    ).astype(np.uint8)
    v = np.clip(
        128 + 112.0 * r / 255 - 93.786 * g / 255 - 18.214 * b / 255,
        16, 240
    ).astype(np.uint8)

    # Interleave: U, Y1, V, Y2 per pixel pair
    uyvy = np.stack([u[:, 0::2], y[:, 0::2], v[:, 0::2], y[:, 1::2]], axis=-1)
    return uyvy.tobytes()


def init_display(dev):
    """Initialize the MS9132 display: power on and set 800x600 UYVY mode."""
    write_register(dev, 0x07, [1, 2, 0, 0, 0, 0])  # Power ON
    time.sleep(0.1)

    # Set resolution sequence (must be in this exact order)
    write_register(dev, 0x04, [0, 0, 0, 0, 0, 0])  # Disable bulk gate
    read_register(dev, 0x30)    # Mandatory read
    read_register(dev, 0x33)    # Mandatory read
    read_register(dev, 0xC620)  # Mandatory read
    write_register(dev, 0x03, [3, 0, 0, 0, 0, 0])   # Init
    write_register(dev, 0x01, list(struct.pack(">HHH", FRAME_W, FRAME_H, 0x2200)))  # Resolution + UYVY
    write_register(dev, 0x02, list(struct.pack(">HHH", 0x4200, FRAME_W, FRAME_H)))  # Mode 800x600
    write_register(dev, 0x04, [1, 0, 0, 0, 0, 0])   # Re-enable bulk gate
    write_register(dev, 0x05, [1, 0, 0, 0, 0, 0])   # Enable
    time.sleep(0.3)


def main():
    parser = argparse.ArgumentParser(
        description="Send a static image to the MS9132 LCD (ML-VISION360)"
    )
    parser.add_argument("image", help="Path to the image file")
    parser.add_argument(
        "--size", type=int, default=250,
        help="Image size in frame pixels (default: 250, max recommended: 270)"
    )
    parser.add_argument(
        "--rotate", type=int, default=0,
        help="Rotation in degrees (0, 90, 180, 270)"
    )
    parser.add_argument(
        "--cx", type=int, default=VISIBLE_CENTER_X,
        help=f"Center X in frame coordinates (default: {VISIBLE_CENTER_X})"
    )
    parser.add_argument(
        "--cy", type=int, default=VISIBLE_CENTER_Y,
        help=f"Center Y in frame coordinates (default: {VISIBLE_CENTER_Y})"
    )
    args = parser.parse_args()

    # Load and prepare image
    img = Image.open(args.image).convert("RGB")

    if args.rotate != 0:
        img = img.rotate(args.rotate, expand=True)

    # Resize to fit within size x size box, maintaining aspect ratio
    iw, ih = img.size
    scale = min(args.size / iw, args.size / ih)
    new_w = int(iw * scale) & ~1  # Ensure even width for UYVY
    new_h = int(ih * scale)
    img = img.resize((new_w, new_h), Image.LANCZOS)

    # Center on 800x600 canvas
    px = args.cx - new_w // 2
    py = args.cy - new_h // 2
    canvas = Image.new("RGB", (FRAME_W, FRAME_H), (0, 0, 0))
    canvas.paste(img, (px, py))

    print(f"Image: {iw}x{ih} -> {new_w}x{new_h}")
    print(f"Position: ({px}, {py}) in {FRAME_W}x{FRAME_H} frame")
    if args.rotate:
        print(f"Rotation: {args.rotate} degrees")

    # Convert to UYVY and build frame packet
    uyvy_data = rgb_to_uyvy(canvas)
    header = struct.pack(">HBHBH", 0xFF00, 0, 0, FRAME_W // 16, FRAME_H)
    eof = bytes([0xFF, 0xC0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00])
    frame = header + uyvy_data + eof
    print(f"Frame: {len(frame)} bytes")

    # Open USB device
    dev = usb.core.find(idVendor=VID, idProduct=PID)
    if not dev:
        print("Error: MS9132 device not found (VID:345f PID:9132)")
        print("Make sure the device is connected and you have root access.")
        sys.exit(1)

    # Claim USB interfaces
    for iface in [0, 3]:
        try:
            if dev.is_kernel_driver_active(iface):
                dev.detach_kernel_driver(iface)
        except Exception:
            pass
        usb.util.claim_interface(dev, iface)

    # Initialize display and start sending
    init_display(dev)
    print("Sending frames (Ctrl+C to stop)...")

    frame_count = 0
    while running:
        t0 = time.time()
        ok = send_frame(dev, frame)
        frame_count += 1
        elapsed = time.time() - t0
        print(f"  frame {frame_count} ({elapsed:.1f}s)", end="\r")

        if not ok:
            print(f"\n  USB error, reinitializing...")
            init_display(dev)

    print(f"\n\nSent {frame_count} frames.")
    usb.util.dispose_resources(dev)


if __name__ == "__main__":
    main()
