"""增量解码命令输出，保留编码错误的字节转义并避免分块泄露密钥。"""
import codecs


class StreamOutput:
    def __init__(self, clean, encoding='utf-8'):
        self.clean = clean
        self.owner = getattr(clean, '__self__', None)
        self.encoding = encoding
        self.decoder = codecs.getincrementaldecoder(encoding)(errors='strict')
        self.decode_errors = 0
        self.first_invalid_bytes = None
        self.suppressed = False
        self.pending = ''

    def feed(self, chunk, *, final=False):
        if self.suppressed:
            return ''
        secrets = sorted((value for value in getattr(self.owner, '_secrets', ())
                          if isinstance(value, str) and value), key=len, reverse=True)
        state = self.decoder.getstate()
        try:
            decoded = self.decoder.decode(chunk, final=final)
        except UnicodeDecodeError as exc:
            self.decode_errors += 1
            if secrets:
                # 错误编码会改变密钥的文本形式，不能通过原文脱敏保证安全。
                self.suppressed = True
                self.pending = ''
                self.first_invalid_bytes = None
                return '[输出编码不匹配：此流后续内容已隐藏以保护敏感信息]'
            if self.first_invalid_bytes is None:
                self.first_invalid_bytes = exc.object[exc.start:exc.end][:8].hex()
            self.decoder.setstate(state)
            self.decoder.errors = 'backslashreplace'
            try:
                decoded = self.decoder.decode(chunk, final=final)
            finally:
                self.decoder.errors = 'strict'
        text = self.pending + decoded
        keep = 0
        for secret in secrets:
            for size in range(min(len(text), len(secret) - 1), keep, -1):
                if text.endswith(secret[:size]):
                    keep = size
                    break
        boundary = len(text) - keep
        # Never cut a complete short secret while retaining the prefix of a
        # longer or overlapping one (abc/abcdef and abab are both valid).
        changed = True
        while changed and boundary < len(text):
            changed = False
            for secret in secrets:
                start = text.find(secret)
                while start >= 0:
                    if start < boundary < start + len(secret):
                        boundary = start
                        changed = True
                        break
                    start = text.find(secret, start + 1)
        self.pending = text[boundary:]
        released = self.clean(text[:boundary])
        if final and self.pending:
            released += '[REDACTED]'
            self.pending = ''
        return released
