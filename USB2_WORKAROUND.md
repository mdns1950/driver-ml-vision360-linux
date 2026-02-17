# USB 2.0 Flow Control Workaround

## The Problem

The MacroSilicon MS9132 chip has a **double-buffered FIFO** on the bulk OUT endpoint (EP `0x04`) that can only hold **2 packets** (1024 bytes total at wMaxPacketSize=512).

Once the FIFO is full, the device **NAKs indefinitely** -- it never signals readiness for more data through normal USB 2.0 flow control. This means a standard bulk transfer of a full frame (960,000+ bytes) will stall after the first 1024 bytes.

**This issue does NOT occur on USB 3.0**, which uses NRDY/ERDY signaling for native flow control.

## The Solution

After every **1024-byte chunk**, the host must perform a 3-step "rearm" sequence:

### Step 1: Disable bulk gate (HID SET_REPORT)

```
bmRequestType: 0x21  (Class, Interface, Out)
bRequest:      0x09  (SET_REPORT)
wValue:        0x0300
wIndex:        0x0000
Payload:       [0xA6, 0x04, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00]
```

### Step 2: Re-enable bulk gate (HID SET_REPORT)

```
bmRequestType: 0x21
bRequest:      0x09
wValue:        0x0300
wIndex:        0x0000
Payload:       [0xA6, 0x04, 0x01, 0x00, 0x00, 0x00, 0x00, 0x00]
```

### Step 3: Clear endpoint halt (USB standard request)

```
bmRequestType: 0x02  (Standard, Endpoint, Out)
bRequest:      0x01  (CLEAR_FEATURE)
wValue:        0x0000 (ENDPOINT_HALT)
wIndex:        0x0004 (EP 0x04)
```

This resets the host-side endpoint state and allows the next chunk to be sent.

## Transfer Flow

```
for each 1024-byte chunk in frame_data:
    1. USB Bulk OUT: send chunk to EP 0x04
    2. HID SET_REPORT: write reg 0x04 = [0x00]  (disable gate)
    3. HID SET_REPORT: write reg 0x04 = [0x01]  (enable gate)
    4. USB CLEAR_FEATURE(ENDPOINT_HALT) on EP 0x04
```

## Performance Impact

| Connection | Frame Time (800x600) | Throughput |
|------------|---------------------|------------|
| USB 3.0 | ~10ms | ~96 MB/s |
| USB 2.0 | ~7.5s | ~125 KB/s |

The USB 2.0 path is ~750x slower due to the overhead of 3 control transfers per 1024-byte chunk (~937 rearm cycles per 800x600 frame).

## Kernel Driver Implementation

In the kernel driver (`ms912x_transfer.c`), the USB speed is detected at runtime:

```c
if (usbdev->speed >= USB_SPEED_SUPER) {
    // USB 3.0+: scatter-gather, native flow control
    usb_sg_init(...);
    usb_sg_wait(...);
} else {
    // USB 2.0: chunked transfer with rearm
    ms912x_usb2_transfer(request);
}
```

The rearm function acquires a mutex (`hid_lock`) to prevent conflicts with concurrent EDID reads or connector detection on the same HID endpoint.

## Python Implementation

```python
def rearm(dev):
    # Step 1: Disable bulk gate
    buf = bytearray(8)
    buf[0] = 0xA6; buf[1] = 0x04
    dev.ctrl_transfer(0x21, 0x09, 0x0300, 0, bytes(buf), 1000)

    # Step 2: Re-enable bulk gate
    buf2 = bytearray(8)
    buf2[0] = 0xA6; buf2[1] = 0x04; buf2[2] = 0x01
    dev.ctrl_transfer(0x21, 0x09, 0x0300, 0, bytes(buf2), 1000)

    # Step 3: Clear endpoint halt
    dev.ctrl_transfer(0x02, 0x01, 0x0000, 0x0004, None, 5000)

def send_frame(dev, data):
    offset = 0
    while offset < len(data):
        chunk = data[offset:offset+1024]
        offset += dev.write(0x04, chunk, timeout=5000)
        rearm(dev)
```

## Discovery Process

This workaround was discovered through systematic testing:

1. Initial observation: bulk transfers stall after ~1KB on USB 2.0
2. USB analyzer showed device sending NAK after 2 packets
3. Tested various approaches: ZLP, URB_ZERO_PACKET, different chunk sizes
4. Breakthrough: `CLEAR_FEATURE(ENDPOINT_HALT)` after bulk writes allows continued transfer
5. Further refinement: register 0x04 toggle (gate control) is also required for reliable operation
6. Final solution: the 3-step rearm sequence (disable gate, enable gate, clear halt) works reliably
