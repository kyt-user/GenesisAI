"""线程安全的附件草稿：排队或登记失败时仍保留冻结的图片像素。"""
from threading import Lock

from genesisai.core.media.images import prepare_path
from genesisai.shared.messages import UserInput


class Attachments:
    def __init__(self):
        self._images = []
        self._reserved_bytes = 0
        self._lock = Lock()

    def add(self, path, access, config):
        image = prepare_path(path, access, config)
        return self.add_image(image, config)

    def add_image(self, image, config):
        """将已经校验并冻结的图片追加到待发送草稿。"""
        with self._lock:
            if self._reserved_bytes + sum(p.storage_bytes for p in self._images) + image.storage_bytes > config.max_pending_image_bytes:
                raise ValueError('待发送原图与预览超过附件内存配额；可分次发送或调整 max_pending_image_bytes')
            self._images.append(image)
        return image

    def request(self, text):
        with self._lock:
            return UserInput(text, tuple(self._images))

    def consume(self, images, *, reserve=False):
        with self._lock:
            identities = {id(p) for p in images}
            self._images = [p for p in self._images if id(p) not in identities]
            if reserve:
                self._reserved_bytes += sum(p.storage_bytes for p in images)

    def finish_submission(self, images, *, restore=False):
        """释放一次提交预留的配额，失败时恢复其附件草稿。"""
        with self._lock:
            self._reserved_bytes -= sum(p.storage_bytes for p in images)
            if restore:
                self._images = list(images) + self._images

    def remove_last(self):
        with self._lock:
            return self._images.pop() if self._images else None

    def clear(self):
        with self._lock:
            self._images.clear()

    def summary(self):
        return [{'name': p.name, 'width': p.width, 'height': p.height, 'bytes': len(p.data)}
                for p in self.request('').images]
