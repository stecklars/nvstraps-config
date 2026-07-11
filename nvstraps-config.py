#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
#
# nvstraps-config.py — Linux configuration tool for NvStrapsReBar v0.3
#
# Writes/reads the NvStrapsReBar configuration EFI variable directly via
# efivarfs, replacing the Windows-only ReBarState tool. Written for and
# tested with the NvStrapsReBar *v0.3 release* wire format ONLY — it is
# NOT compatible with builds from the project's master branch (the
# variable layout changed after v0.3).
#
#   NvStrapsReBar: https://github.com/terminatorul/NvStrapsReBar
#   Background:    https://larssteck.de/2026/07/nvidia-dmaallocmapping-crashes-fixed-with-resizable-bar-on-rtx-2070/
#
# ============================ WARNING =====================================
# This tool is only useful if the NvStrapsReBar v0.3 DXE driver is already
# flashed into your motherboard firmware — which is itself a RISKY firmware
# modification that can leave your board unbootable. Do not start here:
# read the NvStrapsReBar documentation and the blog post above first, and
# make sure you have a tested BIOS recovery path (USB BIOS flashback,
# Q-Flash Plus, hardware programmer) BEFORE flashing anything.
#
# This script writes UEFI NVRAM variables as root. A wrong configuration
# is normally harmless (the DXE driver rejects it and reports a status
# code), but the worst case is a hang at POST — recoverable by clearing
# CMOS, which makes the DXE driver disable itself.
#
# Tested on exactly one system: Gigabyte B550 AORUS PRO (F19a) with an
# RTX 2070 (TU106) on openSUSE Tumbleweed. USE AT YOUR OWN RISK.
# ==========================================================================
import os, sys, struct, glob

GUID = "e3ee4a27-e2a2-4435-bba3-184ccad935a8"
EFIVARS = "/sys/firmware/efi/efivars"
CONF = f"{EFIVARS}/NvStrapsReBar-{GUID}"
STATUS = f"{EFIVARS}/NvStrapsReBarStatus-{GUID}"
ATTRS = struct.pack("<I", 0x7)  # NV + BS + RT

STATUS_NAMES = {  # from v0.3 StatusVar.h
    10: "NotLoaded", 20: "Configured", 30: "GPU_Unconfigured",
    40: "Unconfigured", 50: "Cleared", 60: "BridgeFound", 70: "GpuFound",
    80: "GpuStrapsConfigured", 90: "GpuStrapsPreConfigured",
    100: "GpuStrapsConfirm", 110: "GpuDelayElapsed",
    120: "GpuReBarConfigured", 130: "GpuStrapsNoConfirm",
    135: "GpuReBarSizeOverride", 140: "GpuNoReBarCapability",
    150: "GpuExcluded", 159: "NoBridgeConfig", 160: "BadBridgeConfig",
    161: "BridgeNotEnumerated", 162: "NoGpuConfig", 163: "BadGpuConfig",
    170: "EFIAllocationError", 180: "Internal_EFIError",
    190: "NVAR_API_Error", 200: "ParseError",
}

def read_hex(path):
    return int(open(path).read().strip(), 16)

def detect_gpu():
    """Find the NVIDIA VGA device, or honor --gpu <pci-address>."""
    if "--gpu" in sys.argv:
        addr = sys.argv[sys.argv.index("--gpu") + 1]
        if not addr.startswith("0000:"):
            addr = "0000:" + addr
        path = f"/sys/bus/pci/devices/{addr}"
        if not os.path.isdir(path):
            sys.exit(f"error: no PCI device at {addr}")
        return addr, path
    gpus = []
    for path in sorted(glob.glob("/sys/bus/pci/devices/*")):
        try:
            if read_hex(f"{path}/vendor") == 0x10DE and \
               read_hex(f"{path}/class") >> 16 == 0x03:
                gpus.append(path)
        except (OSError, ValueError):
            continue
    if not gpus:
        sys.exit("error: no NVIDIA GPU found (override with --gpu 0000:xx:00.0)")
    if len(gpus) > 1:
        sys.exit("error: multiple NVIDIA GPUs found, pick one with --gpu:\n  "
                 + "\n  ".join(os.path.basename(g) for g in gpus))
    return os.path.basename(gpus[0]), gpus[0]

def show():
    for path, label in ((CONF, "config"), (STATUS, "status")):
        if not os.path.exists(path):
            print(f"{label}: variable NOT present")
            continue
        raw = open(path, "rb").read()
        attrs, data = struct.unpack("<I", raw[:4])[0], raw[4:]
        print(f"{label}: attrs=0x{attrs:x} data={data.hex()}")
        if label == "status" and len(data) >= 8:
            val = struct.unpack("<Q", data[:8])[0]
            code, loc = val & 0xFFFFFFFF, val >> 32
            print(f"  -> status code {code} = {STATUS_NAMES.get(code, 'unknown')}"
                  + (f", pci location word 0x{loc:x}" if loc else ""))

def confirm(payload):
    if "--yes" in sys.argv:
        return
    print("\nAbout to write this configuration to UEFI NVRAM:")
    print(f"  {payload.hex()}")
    print("Only proceed if the NvStrapsReBar v0.3 DXE driver is flashed in your")
    print("firmware and you have a tested BIOS recovery path. A CMOS clear")
    print("disables the driver again if anything goes wrong.")
    if input("Type YES to continue: ").strip() != "YES":
        sys.exit("aborted, nothing written.")

def write(payload):
    confirm(payload)
    if os.path.exists(CONF):
        os.system(f"chattr -i {CONF} 2>/dev/null")
    with open(CONF, "wb") as f:
        f.write(ATTRS + payload)
    print(f"wrote {len(payload)} bytes: {payload.hex()}")

def build_full_config():
    """GPUConfig (24B) + BridgeConfig (7B) harvested live from sysfs.

    v0.3 DXE requirements (SetupNvStraps.c): bar0 below 4G, 16-byte aligned,
    naturally aligned to its size; bridge matched by secondary bus.
    """
    gpu_addr, gpu_sysfs = detect_gpu()
    gpu_bus = int(gpu_addr.split(":")[1], 16)
    dev_id = read_hex(f"{gpu_sysfs}/device")
    sub_ven = read_hex(f"{gpu_sysfs}/subsystem_vendor")
    sub_dev = read_hex(f"{gpu_sysfs}/subsystem_device")
    base, top = (int(x, 16) for x in
                 open(f"{gpu_sysfs}/resource").readline().split()[:2])
    assert top < 0xFFFFFFFF and base % 16 == 0 and base % (top - base + 1) == 0, \
        f"BAR0 {base:#x}-{top:#x} fails DXE constraints"
    bridge = os.path.basename(os.path.dirname(os.path.realpath(gpu_sysfs)))
    br_path = f"/sys/bus/pci/devices/{bridge}"
    br_ven, br_dev = read_hex(f"{br_path}/vendor"), read_hex(f"{br_path}/device")
    _, br_bus, br_df = bridge.split(":")
    br_d, br_f = (int(x, 16) for x in br_df.split("."))

    gpucfg = struct.pack("<HHHBBQQ", dev_id, sub_ven, sub_dev,
                         gpu_bus, 0x00, base, top)
    brcfg = struct.pack("<HHBBB", br_ven, br_dev, int(br_bus, 16),
                        br_d << 3 | br_f, gpu_bus)
    sizes = [a for a in sys.argv[2:] if a.isdigit()]
    # nPciBarSize: 2^n MB cap for firmware-side BAR allocation at POST
    # (13 = 8 GB). 0 would mean straps-only (no firmware allocation).
    pci_bar_size = int(sizes[0]) if sizes else 13
    payload = (bytes([pci_bar_size, 0x01])  # PCI-side target, global enable
               + bytes([0x00])          # 0 GPU selectors
               + bytes([0x01]) + gpucfg # 1 GPU config
               + bytes([0x01]) + brcfg) # 1 bridge config
    print(f"GPU {gpu_addr}: {dev_id:04x} (subsys {sub_ven:04x}:{sub_dev:04x}) "
          f"BAR0 {base:#x}-{top:#x}, bridge {bridge} ({br_ven:04x}:{br_dev:04x}), "
          f"PCI BAR target 2^{pci_bar_size} MB")
    return payload

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "show"
    if cmd == "show":
        show()
    elif cmd == "enable-full":
        write(build_full_config())
        print("full config written (global enable + GPUConfig + BridgeConfig). Reboot to apply.")
    elif cmd == "disable":
        write(bytes([0x00, 0x00, 0x00, 0x00, 0x00]))
        print("config zeroed. Reboot to apply.")
    else:
        sys.exit(f"usage: {sys.argv[0]} show | enable-full [pci-bar-size-exp] [--gpu 0000:xx:00.0] [--yes] | disable")
