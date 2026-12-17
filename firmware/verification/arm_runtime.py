"""Run compiled Cortex-M3 code, not an electrical simulator. Requires unicorn 2.1.4."""

import struct
import sys
import unittest
from pathlib import Path

from unicorn import (
    UC_ARCH_ARM,
    UC_HOOK_MEM_READ,
    UC_HOOK_MEM_WRITE,
    UC_MODE_MCLASS,
    UC_MODE_THUMB,
    Uc,
)
from unicorn.arm_const import (
    UC_ARM_REG_LR,
    UC_ARM_REG_PC,
    UC_ARM_REG_SP,
    UC_CPU_ARM_CORTEX_M3,
)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "host"))
from turner_link import decode, encode

FLASH = 0x08000000
IDR, BSRR = 0x40010808, 0x40010810
CCR, CCER = 0x40000034, 0x40000020
SR, DR, CR = 0x40004400, 0x40004404, 0x4000440C
IWDG = 0x40003000
END = FLASH + 0xE000
STORE = FLASH + 0xF800
KEY, STATUS, CONTROL, PAGE = 0x40022004, 0x4002200C, 0x40022010, 0x40022014


class Board:
    def __init__(self, variant="", journal=None):
        self.variant = variant
        code = (ROOT / "build/stm32" / ("page_turner" + variant + ".bin")).read_bytes()
        self.cpu = cpu = Uc(UC_ARCH_ARM, UC_MODE_MCLASS | UC_MODE_THUMB)
        cpu.ctl_set_cpu_model(UC_CPU_ARM_CORTEX_M3)
        for addr, size in [
            (FLASH, 65536),
            (0x20000000, 20480),
            (0x40000000, 0x23000),
            (0xE000E000, 4096),
            (0x1FFFF000, 4096),
        ]:
            cpu.mem_map(addr, size)
        cpu.mem_write(FLASH, code)
        cpu.mem_write(STORE, journal if journal is not None else b"\xff" * 2048)
        self.write(CONTROL, 128)
        self.keys = []
        self.erases = []
        self.writes = []
        for start, end in ((STORE, STORE + 2047), (KEY, CONTROL)):
            cpu.hook_add(UC_HOOK_MEM_WRITE, self.flash_write, begin=start, end=end)
        self.write(0x1FFFF7E0, 64)
        self.write(0x40021000, 0x02020000)  # HSE and PLL ready
        cpu.hook_add(
            UC_HOOK_MEM_READ, self.clock_status, begin=0x40021004, end=0x40021007
        )
        self.write(IDR, 10)
        self.time = 0
        self.trace = []
        self.output = bytearray()
        for addr in (CCR, CCER, BSRR, DR, IWDG):
            cpu.hook_add(UC_HOOK_MEM_WRITE, self.observe, begin=addr, end=addr + 3)
        wfi = [i for i in range(0, len(code), 2) if code[i : i + 2] == b"\x30\xbf"]
        if len(wfi) != 1:
            raise RuntimeError("expected a single main-loop WFI")
        self.wait = FLASH + wfi[0]
        cpu.reg_write(UC_ARM_REG_SP, self.read(FLASH))
        self.execute(self.read(FLASH + 4), self.wait)

    def flash_write(self, cpu, access, addr, size, value, context):
        # Immediate completion; no analog timing, brownout or endurance model.
        if addr == KEY:
            self.keys.append(value)
            if self.keys == [0x45670123, 0xCDEF89AB]:
                self.write(CONTROL, 0)
                self.keys.clear()
        elif addr == CONTROL and value in (1, 2) and self.read(CONTROL) & 128:
            raise RuntimeError("flash locked")
        elif addr == CONTROL and value == 0x42:
            page = self.read(PAGE)
            if page not in (STORE, STORE + 1024) or self.read(CONTROL) != 2:
                raise RuntimeError("invalid page erase")
            cpu.mem_write(page, b"\xff" * 1024)
            self.erases.append(page)
            self.write(STATUS, 32)
        elif STORE <= addr < STORE + 2048:
            if (
                size != 2
                or addr % 2
                or self.read(CONTROL) != 1
                or cpu.mem_read(addr, 2) != b"\xff" * 2
            ):
                raise RuntimeError(
                    f"unexpected program {addr:x} {size} {self.read(CONTROL)} {cpu.mem_read(addr, 2).hex()}"
                )
            self.writes.append(addr)
            self.write(STATUS, 32)

    def clock_status(self, cpu, access, addr, size, value, context):
        cfgr = self.read(addr)
        self.write(addr, (cfgr & ~12) | ((cfgr & 3) << 2))

    def observe(self, cpu, access, addr, size, value, context):
        if addr == DR:
            self.output.append(value)
        else:
            self.trace.append((self.time, addr, value))

    def read(self, addr):
        return struct.unpack("<I", self.cpu.mem_read(addr, 4))[0]

    def write(self, addr, n):
        self.cpu.mem_write(addr, struct.pack("<I", n))

    def execute(self, start, end):
        self.cpu.emu_start(start | 1, end, count=200000)
        if self.cpu.reg_read(UC_ARM_REG_PC) != end:
            raise RuntimeError("firmware did not reach expected boundary")

    def irq(self, index):
        # Model completed interrupt service, not NVIC arbitration or cycle count.
        saved = self.cpu.context_save()
        self.cpu.reg_write(UC_ARM_REG_LR, END | 1)
        self.execute(self.read(FLASH + 4 * index), END)
        self.cpu.context_restore(saved)

    def advance(self, n, pressed=False):
        self.write(IDR, 8 if pressed else 10)
        for _ in range(n):
            self.time += 1
            self.irq(15)
            self.execute(self.wait + 2, self.wait)

    def replies(self):
        self.write(SR, 128)
        for _ in range(1025):
            if not self.read(CR) & 128:
                break
            self.irq(16 + 38)
        else:
            raise RuntimeError("TX did not drain")
        data = self.output.splitlines()
        self.output.clear()
        return [decode(bytes(line)) for line in data]

    def send(self, body):
        for byte in encode(body):
            if self.variant == "_wokwi":
                self.write(IDR, 2)
                self.write(0x40010414, 8)
                self.irq(16 + 9)
                for bit in range(9):
                    self.write(IDR, 2 | (8 if bit == 8 or byte & (1 << bit) else 0))
                    self.write(0x40000410, 1)
                    self.irq(16 + 29)
            else:
                self.write(DR, byte)
                self.write(SR, 32)
                self.irq(16 + 38)
        self.advance(3)
        return self.replies()


class Runtime(unittest.TestCase):
    def test_local_button(self):
        for variant in ("", "_wokwi", "_flash"):
            with self.subTest(variant=variant):
                b = Board(variant)
                self.assertEqual(b.read(CCER), 0)
                self.assertEqual((b.read(0x40000028), b.read(0x4000002C)), (71, 19999))
                self.assertEqual(b.replies()[0].state, "DISARMED")
                b.advance(18, True)
                b.advance(40)
                self.assertEqual(b.read(CCER), 0)
                b.advance(150, True)
                b.advance(500)
                self.assertEqual(b.replies()[-1].state, "READY")
                self.assertEqual((b.read(CCER), b.read(CCR)), (1, 1500))
                b.advance(100, True)
                b.advance(100)
                b.advance(110, True)
                b.advance(1400)
                turns = [r for r in b.replies() if r.prefix == "EVT DONE"]
                self.assertEqual([r.last for r in turns], [1])
                pulses = [(t, v) for t, a, v in b.trace if a == CCR and v]
                self.assertEqual(
                    [v for t, v in pulses],
                    list(range(1500, 1901, 20)) + list(range(1880, 1499, -20)),
                )
                lights = {t: v for t, a, v in b.trace if a == BSRR}
                self.assertEqual(
                    (lights[200], lights[700], lights[1200]), (16, 1 << 20, 16)
                )
                self.assertEqual(pulses[21][0] - pulses[20][0], 420)
                self.assertTrue(
                    all(
                        pulses[i][0] - pulses[i - 1][0] == 20
                        for i in range(2, 41)
                        if i != 21
                    )
                )
                b.advance(1300, True)
                b.advance(100)
                self.assertEqual(b.read(CCER), 0)
                self.assertEqual(b.replies()[-1].state, "DISARMED")
                feeds = [t for t, a, v in b.trace if a == IWDG and v == 0xAAAA]
                self.assertEqual(
                    feeds,
                    [] if variant == "_wokwi" else list(range(0, b.time + 1, 100)),
                )

    def test_storage_guards(self):
        for variant in ("", "_wokwi", "_flash"):
            with self.subTest(variant=variant):
                b = Board(variant)
                b.replies()
                b.send("OPEN 42")
                b.write(0x1FFFF7E0, 128)
                expected = "ERR STORAGE" if variant == "_flash" else "ERR UNSUPPORTED"
                self.assertEqual(b.send("SAVECFG 42")[0].prefix, expected)
                b.write(0x1FFFF7E0, 64)
                b.send("ARM 42")
                expected = (
                    "ERR NOT_DISARMED" if variant == "_flash" else "ERR UNSUPPORTED"
                )
                self.assertEqual(b.send("SAVECFG 42")[0].prefix, expected)
                self.assertEqual((b.writes, b.erases), ([], []))

    def test_flash_restart(self):
        b = Board("_flash")
        b.replies()
        b.send("OPEN 42")
        for target in range(1800, 1833):
            cmd = f"SETCFG 42 1000 2000 1500 {target} 400 400 400 300 500 3000 0 0"
            self.assertEqual(b.send(cmd)[0].prefix, "OK SETCFG")
            self.assertEqual(b.send("SAVECFG 42")[0].prefix, "OK SAVECFG")
            self.assertEqual(b.read(CONTROL), 128)
        self.assertEqual(b.erases, [STORE])
        count = len(b.writes)
        self.assertEqual(b.send("SAVECFG 42")[0].prefix, "OK SAVECFG")
        self.assertEqual(len(b.writes), count)
        journal = b.cpu.mem_read(STORE, 2048)
        for target in (1832, 1831):
            reboot = Board("_flash", bytes(journal))
            self.assertEqual(reboot.replies()[0].state, "DISARMED")
            reboot.send("OPEN 42")
            self.assertEqual(
                reboot.send("GETCFG 42")[0].prefix,
                f"OK GETCFG 1000 2000 1500 {target} 400 400",
            )
            journal[0] ^= 1  # corrupt newest slot, expect fallback across pages

    def test_serial_and_watch(self):
        for variant in ("", "_wokwi", "_flash"):
            with self.subTest(variant=variant):
                b = Board(variant)
                b.replies()
                self.assertEqual(b.send("OPEN 42")[0].prefix, "OK OPEN")
                self.assertEqual(b.send("WATCH 42")[0].prefix, "OK WATCH")
                self.assertEqual(b.send("ARM 42")[0].prefix, "OK ARM ACCEPTED")
                b.advance(510)
                self.assertEqual(b.replies()[-1].state, "READY")
                self.assertEqual(b.send("TURN 42 1")[0].prefix, "OK TURN ACCEPTED")
                self.assertEqual(b.send("TURN 42 1")[0].prefix, "OK TURN ACTIVE")
                self.assertEqual(b.send("TURN 42 2")[0].prefix, "ERR TURN BUSY")
                b.advance(1550, True)
                self.assertEqual(b.replies()[-1].prefix, "EVT DONE")
                b.advance(1500)
                self.assertEqual(b.replies()[-1].error, "LINK")
                self.assertEqual(b.read(CCER), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
