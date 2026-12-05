"""Disposable, deterministic ISO9660, CUE/BIN and GDI integration fixtures."""

import random

def make_fixtures(root):
    """Generate an ISO9660 volume and optical layouts without external authoring tools."""
    root.mkdir()
    image = bytearray(128 * 2048)
    def both(v, width):
        return v.to_bytes(width, "little") + v.to_bytes(width, "big")
    def record(block, size, name, flags):
        identifier = bytes((name,)) if isinstance(name, int) else name
        data = bytearray(33 + len(identifier) + (len(identifier) % 2 == 0))
        data[0] = len(data)
        data[2:10] = both(block, 4)
        data[10:18] = both(size, 4)
        data[18:25] = bytes((126, 12, 3, 0, 0, 0, 0))
        data[25] = flags
        data[28:32] = both(1, 2)
        data[32] = len(identifier)
        data[33:33+len(identifier)] = identifier
        return data
    p = memoryview(image)[16*2048:17*2048]
    p[:7] = b"\x01CD001\x01"
    p[8:40] = b"ROMPREPPER".ljust(32)
    p[40:72] = b"DISPOSABLE".ljust(32)
    p[80:88] = both(128, 4)
    p[120:128] = both(1, 2) * 2
    p[128:132] = both(2048, 2)
    p[132:140] = both(10, 4)
    p[140:144] = (18).to_bytes(4, "little")
    p[148:152] = (19).to_bytes(4, "big")
    p[156:190] = record(20, 2048, 0, 2)
    p[881] = 1
    image[17*2048:17*2048+7] = b"\xffCD001\x01"
    payload = b"RomPrepper generated fixture\r\n"
    for i, order in ((18, "little"), (19, "big")):
        image[i*2048:i*2048+10] = b"\x01\0" + (20).to_bytes(4, order) + (1).to_bytes(2, order) + b"\0\0"
    directory = record(20, 2048, 0, 2) + record(20, 2048, 1, 2) + record(21, len(payload), b"FIXTURE.TXT;1", 0)
    image[20*2048:20*2048+len(directory)] = directory
    image[21*2048:21*2048+len(payload)] = payload
    iso = bytes(image)
    audio = random.Random(413).randbytes(2352 * 300)
    def fixture(case, name, descriptor, files):
        path = root / case
        path.mkdir()
        for filename, data in files.items():
            (path / filename).write_bytes(data)
        (path / name).write_text(descriptor)
        return path / name
    def image(case):
        path = root / case
        path.mkdir()
        iso_path = path / "Disc.iso"
        iso_path.write_bytes(iso)
        return iso_path

    return {
        "single": fixture("A", "Single data.cue", 'FILE "雪 ; $(literal).bin" BINARY\nTRACK 01 MODE1/2048\nINDEX 01 00:00:00\n', {"雪 ; $(literal).bin": iso}),
        "multi": fixture("B", "Multiple audio.cue", 'FILE "Audio both.bin" BINARY\nTRACK 01 AUDIO\nINDEX 01 00:00:00\nTRACK 02 AUDIO\nINDEX 00 00:02:00\nINDEX 01 00:02:10\n', {"Audio both.bin": audio}),
        "mixed": fixture("C", "Mixed.cue", 'FILE "Data.bin" BINARY\nTRACK 01 MODE1/2048\nINDEX 01 00:00:00\nFILE "Audio.bin" BINARY\nTRACK 02 AUDIO\nPREGAP 00:02:00\nINDEX 01 00:00:00\n', {"Data.bin": iso,"Audio.bin":audio}),
        "files": fixture("D", "Separate.cue", 'FILE "Premier.bin" BINARY\nTRACK 01 AUDIO\nINDEX 01 00:00:00\nFILE "Second.bin" BINARY\nTRACK 02 AUDIO\nINDEX 01 00:00:00\n', {"Premier.bin":audio[:2352*150],"Second.bin":audio[2352*150:]}),
        "gdi": fixture("E", "GD layout.gdi", '3\n1 0 4 2048 "low.bin" 0\n2 600 0 2352 "audio.bin" 0\n3 45000 4 2048 "high.bin" 0\n', {"low.bin":iso,"audio.bin":audio,"high.bin":iso.replace(b"generated",b"alternate")}),
        "iso_cd": image("F"),
        "iso_dvd": image("G"),
    }
