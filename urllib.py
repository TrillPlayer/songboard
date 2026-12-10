_HEX = b"0123456789ABCDEF"

def quote(s, safe="/"):
    if isinstance(s, str):
        s = s.encode()
    safe = safe.encode() if isinstance(safe, str) else safe

    return "".join(
        chr(b) if (b >= 0x21 and b <= 0x7e and b in safe or
                   b >= 0x30 and b <= 0x39 or
                   b >= 0x41 and b <= 0x5a or
                   b >= 0x61 and b <= 0x7a or
                   b in b"-_.~")
        else "%%%02X" % b
        for b in s
    )

def unquote(s):
    if isinstance(s, str):
        s = s.encode()

    out = bytearray()
    i = 0

    while i < len(s):
        if s[i] == 37 and i + 2 < len(s):  # %
            try:
                out.append(int(s[i + 1:i + 3], 16))
                i += 3
                continue
            except ValueError:
                pass
        out.append(s[i])
        i += 1

    return bytes(out).decode()
