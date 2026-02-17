# MS9132 USB Protocol Documentation

Complete protocol documentation for the MacroSilicon MS9132 USB-to-Display adapter, reverse-engineered from Windows driver USB captures.

## USB Device Information

| Property | Value |
|----------|-------|
| Vendor ID | `0x345f` (USB 3.0) / `0x534d` (USB 2.0) |
| Product ID | `0x9132` (USB 3.0) / `0x6021` or `0x0821` (USB 2.0) |
| Interface 0 | HID - Control/Register access |
| Interface 3 | Vendor-specific - Bulk data transfer |
| Bulk OUT Endpoint | `0x04` |
| Interface class | `0xFF/0x00/0x00` (Vendor-specific) |

## 1. Register Access (HID Control Transfers)

All register operations use HID SET_REPORT / GET_REPORT on Interface 0.

### 1.1 Write Register

Writes up to 6 bytes to an 8-bit register address.

```
Direction:  HOST -> DEVICE (SET_REPORT)
bmRequestType: 0x21 (Class, Interface, Host-to-Device)
bRequest:      0x09 (SET_REPORT)
wValue:        0x0300
wIndex:        0x0000
wLength:       8

Payload (8 bytes):
  [0]    = 0xA6          (write command)
  [1]    = address        (8-bit register address)
  [2..7] = data[0..5]    (6 bytes of data, zero-padded)
```

### 1.2 Read Register

Reads a single byte from a 16-bit register address (two-step: SET_REPORT then GET_REPORT).

**Step 1: Send read request**
```
Direction:  HOST -> DEVICE (SET_REPORT)
bmRequestType: 0x21
bRequest:      0x09
wValue:        0x0300
wIndex:        0x0000
wLength:       8

Payload (8 bytes):
  [0]    = 0xB5          (read command)
  [1]    = addr_hi       (address >> 8)
  [2]    = addr_lo       (address & 0xFF)
  [3..7] = 0x00          (unused)
```

**Step 2: Get response**
```
Direction:  DEVICE -> HOST (GET_REPORT)
bmRequestType: 0xA1
bRequest:      0x01
wValue:        0x0300
wIndex:        0x0000
wLength:       8

Response (8 bytes):
  [0..2] = echo of request
  [3]    = register value (single byte)
  [4..7] = 0x00
```

## 2. Power Control

### Power ON
```
Write register 0x07: [0x01, 0x02, 0x00, 0x00, 0x00, 0x00]
```

### Power OFF
```
Write register 0x07: [0x00, 0x00, 0x00, 0x00, 0x00, 0x00]
```

## 3. Resolution / Mode Setting

The resolution must be set in a specific sequence. Deviating from this order causes the device to malfunction.

```
Step 1: Write reg 0x04 = [0x00, ...]         # Disable bulk gate
Step 2: Read reg 0x30                         # Mandatory (purpose unknown)
Step 3: Read reg 0x33                         # Mandatory (purpose unknown)
Step 4: Read reg 0xC620                       # Mandatory (purpose unknown)
Step 5: Write reg 0x03 = [0x03, ...]         # Init (purpose unknown)
Step 6: Write reg 0x01 = [W_hi, W_lo, H_hi, H_lo, PF_hi, PF_lo]
        # Resolution + pixel format (big-endian)
        # Example 800x600 UYVY: [0x03, 0x20, 0x02, 0x58, 0x22, 0x00]
Step 7: Write reg 0x02 = [M_hi, M_lo, W_hi, W_lo, H_hi, H_lo]
        # Mode number + resolution (big-endian)
        # Example 800x600: [0x42, 0x00, 0x03, 0x20, 0x02, 0x58]
Step 8: Write reg 0x04 = [0x01, ...]         # Re-enable bulk gate
Step 9: Write reg 0x05 = [0x01, ...]         # Enable (purpose unknown)
```

### Pixel Formats

| Code | Format | Bytes/pixel |
|------|--------|-------------|
| `0x2200` | UYVY 4:2:2 | 2 (shared U/V) |
| `0x1100` | RGB | 3 |

**Note:** UYVY (`0x2200`) is the only format confirmed to work reliably.

## 4. Frame Data Transfer

Frame data is sent via USB Bulk OUT endpoint `0x04`.

### 4.1 Frame Packet Structure

```
+------------------+---------------------------+------------------+
| Header (8 bytes) | UYVY Pixel Data           | EOF (8 bytes)    |
+------------------+---------------------------+------------------+
```

### 4.2 Frame Header

```
Offset  Size   Description
0       2      Magic: 0xFF00 (big-endian)
2       1      X position / 16 (horizontal offset in 16-pixel units)
3       2      Y position (big-endian, pixel units)
5       1      Width / 16 (in 16-pixel units)
6       2      Height (big-endian, pixel units)
```

**Important:** X position and width must be multiples of 16.

### 4.3 Pixel Data (UYVY)

BT.601 limited-range YCbCr 4:2:2 encoding:

```
Byte order per pixel pair: U, Y1, V, Y2

BT.601 conversion from RGB:
  Y  = 16  + (65.481 * R + 128.553 * G + 24.966 * B) / 255
  Cb = 128 + (-37.797 * R - 74.203 * G + 112.0 * B) / 255
  Cr = 128 + (112.0 * R - 93.786 * G - 18.214 * B) / 255

  Y  range: [16, 235]
  Cb range: [16, 240]
  Cr range: [16, 240]
```

Pixel data size = `width * height * 2` bytes.

### 4.4 End-of-Frame Marker

```
8 bytes: [0xFF, 0xC0, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00]
```

### 4.5 Total Frame Size

```
Total = 8 (header) + width * height * 2 (pixels) + 8 (EOF)
Example: 800x600 = 8 + 960000 + 8 = 960016 bytes
```

## 5. USB 2.0 Bulk Transfer Workaround

On USB 2.0 connections, the MS9132 bulk OUT endpoint has a double-buffered FIFO that holds only 2 packets (1024 bytes at wMaxPacketSize=512). After the FIFO fills, the device NAKs indefinitely.

See [USB2_WORKAROUND.md](USB2_WORKAROUND.md) for the full workaround details.

## 6. Connector Detection

```
Read register 0x32:
  0x01 = Display connected
  0x00 = Display disconnected
```

## 7. EDID Access

The display's EDID data is accessible via register reads starting at address `0xC000`:

```
for i in 0..127:
    edid[i] = read_register(0xC000 + i)
```

## 8. Internal Register Map

The device has internal timing registers at `0xF2xx` and `0xF3xx` that encode video timing parameters:

| Register | Description |
|----------|-------------|
| `0xF204` | Horizontal active pixels (16-bit BE) |
| `0xF206` | Vertical active pixels (16-bit BE) |
| `0xF398` | Horizontal total (16-bit BE) |
| `0xF39A` | Vertical total (16-bit BE) |
| `0xF39C` | Horizontal sync width |
| `0xF39E` | Vertical sync width |
| `0xF3A0` | H back porch + H sync |
| `0xF3A2` | H total - H front porch |
| `0xF3A4` | V back porch + V sync |
| `0xF3A6` | V total - V front porch |

These registers are read-only and reflect the current video timing configuration set by the mode command.

## 9. Display Timeout

The MS9132 has an internal timeout. If no frame data is received within a few seconds, the chip reverts to displaying a built-in "Welcome" screen. To maintain a custom image on the display, frames must be sent continuously.
