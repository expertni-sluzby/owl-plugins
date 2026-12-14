"""Open the seal owl puts on a database access for a personal API token.

The key is HKDF-SHA256 (RFC 5869) of the token, with the salt owl chose and the
info string "owl-database-access-v1". The payload is AES-256-GCM. The grant id
is the additional data. Standard library only. owl's TokenBoundCipher is the
other half; tests/db-tunnel-test.py pins one ciphertext from it.
"""

import base64
import hashlib
import hmac
import json

INFO = b"owl-database-access-v1"
VERSION = 1

_SBOX = (
    0x63, 0x7c, 0x77, 0x7b, 0xf2, 0x6b, 0x6f, 0xc5, 0x30, 0x01, 0x67, 0x2b, 0xfe, 0xd7, 0xab, 0x76,
    0xca, 0x82, 0xc9, 0x7d, 0xfa, 0x59, 0x47, 0xf0, 0xad, 0xd4, 0xa2, 0xaf, 0x9c, 0xa4, 0x72, 0xc0,
    0xb7, 0xfd, 0x93, 0x26, 0x36, 0x3f, 0xf7, 0xcc, 0x34, 0xa5, 0xe5, 0xf1, 0x71, 0xd8, 0x31, 0x15,
    0x04, 0xc7, 0x23, 0xc3, 0x18, 0x96, 0x05, 0x9a, 0x07, 0x12, 0x80, 0xe2, 0xeb, 0x27, 0xb2, 0x75,
    0x09, 0x83, 0x2c, 0x1a, 0x1b, 0x6e, 0x5a, 0xa0, 0x52, 0x3b, 0xd6, 0xb3, 0x29, 0xe3, 0x2f, 0x84,
    0x53, 0xd1, 0x00, 0xed, 0x20, 0xfc, 0xb1, 0x5b, 0x6a, 0xcb, 0xbe, 0x39, 0x4a, 0x4c, 0x58, 0xcf,
    0xd0, 0xef, 0xaa, 0xfb, 0x43, 0x4d, 0x33, 0x85, 0x45, 0xf9, 0x02, 0x7f, 0x50, 0x3c, 0x9f, 0xa8,
    0x51, 0xa3, 0x40, 0x8f, 0x92, 0x9d, 0x38, 0xf5, 0xbc, 0xb6, 0xda, 0x21, 0x10, 0xff, 0xf3, 0xd2,
    0xcd, 0x0c, 0x13, 0xec, 0x5f, 0x97, 0x44, 0x17, 0xc4, 0xa7, 0x7e, 0x3d, 0x64, 0x5d, 0x19, 0x73,
    0x60, 0x81, 0x4f, 0xdc, 0x22, 0x2a, 0x90, 0x88, 0x46, 0xee, 0xb8, 0x14, 0xde, 0x5e, 0x0b, 0xdb,
    0xe0, 0x32, 0x3a, 0x0a, 0x49, 0x06, 0x24, 0x5c, 0xc2, 0xd3, 0xac, 0x62, 0x91, 0x95, 0xe4, 0x79,
    0xe7, 0xc8, 0x37, 0x6d, 0x8d, 0xd5, 0x4e, 0xa9, 0x6c, 0x56, 0xf4, 0xea, 0x65, 0x7a, 0xae, 0x08,
    0xba, 0x78, 0x25, 0x2e, 0x1c, 0xa6, 0xb4, 0xc6, 0xe8, 0xdd, 0x74, 0x1f, 0x4b, 0xbd, 0x8b, 0x8a,
    0x70, 0x3e, 0xb5, 0x66, 0x48, 0x03, 0xf6, 0x0e, 0x61, 0x35, 0x57, 0xb9, 0x86, 0xc1, 0x1d, 0x9e,
    0xe1, 0xf8, 0x98, 0x11, 0x69, 0xd9, 0x8e, 0x94, 0x9b, 0x1e, 0x87, 0xe9, 0xce, 0x55, 0x28, 0xdf,
    0x8c, 0xa1, 0x89, 0x0d, 0xbf, 0xe6, 0x42, 0x68, 0x41, 0x99, 0x2d, 0x0f, 0xb0, 0x54, 0xbb, 0x16,
)
_RCON = (0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1b, 0x36)
_MASK = (1 << 128) - 1


def _xtime(value):
    return ((value << 1) & 0xFF) ^ (0x1B if value & 0x80 else 0)


def _mix_column(column):
    t = column[0] ^ column[1] ^ column[2] ^ column[3]
    u = column[0]
    column[0] ^= t ^ _xtime(column[0] ^ column[1])
    column[1] ^= t ^ _xtime(column[1] ^ column[2])
    column[2] ^= t ^ _xtime(column[2] ^ column[3])
    column[3] ^= t ^ _xtime(column[3] ^ u)
    return column


def _expand(key):
    words = [list(key[i:i + 4]) for i in range(0, 32, 4)]
    for i in range(8, 60):
        temp = words[i - 1][:]
        if i % 8 == 0:
            temp = [_SBOX[b] for b in temp[1:] + temp[:1]]
            temp[0] ^= _RCON[i // 8 - 1]
        elif i % 8 == 4:
            temp = [_SBOX[b] for b in temp]
        words.append([words[i - 8][j] ^ temp[j] for j in range(4)])
    return words


def _encrypt_block(block, words):
    # state[row][column]. The input block is column-major, as AES lays it out.
    state = [[block[row + 4 * column] for column in range(4)] for row in range(4)]

    def add_round(round_index):
        for column in range(4):
            word = words[round_index * 4 + column]
            for row in range(4):
                state[row][column] ^= word[row]

    add_round(0)
    for round_index in range(1, 15):
        for row in range(4):
            state[row] = [_SBOX[b] for b in state[row]]
        for row in range(1, 4):
            state[row] = state[row][row:] + state[row][:row]
        if round_index < 14:
            columns = [_mix_column([state[row][column] for row in range(4)]) for column in range(4)]
            for column in range(4):
                for row in range(4):
                    state[row][column] = columns[column][row]
        add_round(round_index)
    out = bytearray(16)
    for column in range(4):
        for row in range(4):
            out[row + 4 * column] = state[row][column]
    return bytes(out)


def _gmul(x_value, y_value):
    z_value = 0
    v_value = x_value & _MASK
    y_value &= _MASK
    for bit in range(128):
        if (y_value >> (127 - bit)) & 1:
            z_value ^= v_value
        if v_value & 1:
            v_value = (v_value >> 1) ^ (0xE1 << 120)
        else:
            v_value >>= 1
        v_value &= _MASK
    return z_value


def _ghash(hash_key, aad, ciphertext):
    acc = 0
    def take(data):
        nonlocal acc
        padded = data + b"\x00" * ((16 - len(data) % 16) % 16)
        for offset in range(0, len(padded), 16):
            acc = _gmul(acc ^ int.from_bytes(padded[offset:offset + 16], "big"), hash_key)
    take(aad)
    take(ciphertext)
    lengths = (len(aad) * 8).to_bytes(8, "big") + (len(ciphertext) * 8).to_bytes(8, "big")
    acc = _gmul(acc ^ int.from_bytes(lengths, "big"), hash_key)
    return acc.to_bytes(16, "big")


def _inc32(block):
    prefix, counter = block[:-4], int.from_bytes(block[-4:], "big")
    return prefix + ((counter + 1) & 0xFFFFFFFF).to_bytes(4, "big")


def aes_gcm_decrypt(key, nonce, ciphertext, aad):
    if len(key) != 32 or len(nonce) != 12 or len(ciphertext) < 16:
        raise ValueError("the seal is not AES-256-GCM")
    words = _expand(key)
    body, tag = ciphertext[:-16], ciphertext[-16:]
    hash_key = int.from_bytes(_encrypt_block(b"\x00" * 16, words), "big")
    expected = bytes(a ^ b for a, b in zip(
        _encrypt_block(nonce + b"\x00\x00\x00\x01", words),
        _ghash(hash_key, aad, body),
    ))
    if not hmac.compare_digest(expected, tag):
        raise ValueError("the seal does not open with this token")
    counter = nonce + b"\x00\x00\x00\x02"
    plain = bytearray()
    for offset in range(0, len(body), 16):
        stream = _encrypt_block(counter, words)
        chunk = body[offset:offset + 16]
        plain.extend(a ^ b for a, b in zip(chunk, stream))
        counter = _inc32(counter)
    return bytes(plain)


def hkdf(input_key, salt):
    extracted = hmac.new(salt, input_key, hashlib.sha256).digest()
    return hmac.new(extracted, INFO + b"\x01", hashlib.sha256).digest()


def open_credentials(api_token, grant_id, sealed):
    """Return {"tunnelToken", "rolePassword"} or raise ValueError."""
    if not isinstance(sealed, dict) or sealed.get("v") != VERSION:
        raise ValueError("owl sealed the credentials in a form this plugin does not open")
    try:
        salt = base64.b64decode(sealed["salt"], validate=True)
        nonce = base64.b64decode(sealed["nonce"], validate=True)
        ciphertext = base64.b64decode(sealed["ciphertext"], validate=True)
    except (KeyError, ValueError) as error:
        raise ValueError("the sealed credentials are not intact") from error
    key = hkdf(api_token.encode("utf-8"), salt)
    plain = aes_gcm_decrypt(key, nonce, ciphertext, str(grant_id).encode("utf-8"))
    opened = json.loads(plain.decode("utf-8"))
    token = opened.get("tunnelToken")
    if not isinstance(token, str) or not token:
        raise ValueError("the seal did not hold a tunnel token")
    password = opened.get("rolePassword")
    if password is not None and not isinstance(password, str):
        raise ValueError("the seal did not hold a password")
    return {"tunnelToken": token, "rolePassword": password}
