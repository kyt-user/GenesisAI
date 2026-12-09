"""持久化工具调用状态并写入脱敏审计事件。"""

from genesisai.shared.security import ToolError


class CallLedger:
    """持久化工具调用状态并写入脱敏审计事件。"""
    def __init__(self, store, registry=None):
        self.store = store
        self.registry = registry

    def _definition(self, call):
        if self.registry is not None and call.get('name') in self.registry:
            return self.registry.get(call['name']).definition_fingerprint
        return None

    def _version(self, call):
        """状态流转保留本次开始时的版本，失败回执也记录声明来源。"""
        previous = self.store.record.calls.get(call['id'], {})
        return {'definition': previous.get('definition', self._definition(call))}

    def prior(self, call: dict) -> dict | None:
        prior = self.store.record.calls.get(call['id'])
        if prior and prior["call"] != call:
            raise ToolError("duplicate_call_id", "调用 ID 已用于其他参数")
        if prior and prior.get('state') in {'started', 'unknown'}:
            return prior
        if prior and prior.get('definition') != self._definition(call):
            raise ToolError('tool_definition_changed', '工具声明已改变，旧回执已保留；请先核对旧调用结果和已发生的改动，确有后续操作时再用新调用 ID 准备，禁止复用旧确认或结果')
        return prior

    def prepare(self, call: dict, preview: dict, digest_value: str) -> None:
        self.store.record.calls[call['id']] = {
            **self._version(call),
            "call": call,
            "state": "prepared",
            "preview": preview,
            "digest": digest_value,
        }
        self.store.commit()

    def await_input(self, call, question):
        self.store.record.calls[call["id"]] = {**self._version(call), "call": call, "state": "awaiting_input",
                                               "question": question, "executed": False}
        self.store.commit()

    def start(self, call: dict) -> None:
        self.store.record.calls[call['id']] = {**self._version(call), "call": call, "state": "started", "executed": True}
        self.store.commit()

    def finish(self, call: dict, result: dict, elapsed_ms: int) -> None:
        state = "succeeded" if result["ok"] else "failed"
        executed = self.store.record.calls.get(call['id'], {}).get('executed', False)
        self.store.record.calls[call['id']] = {**self._version(call), "call": call, "state": state, "result": result, "executed": executed}
        self.store.commit()
        self.store.event(
            "tool",
            call_id=call["id"],
            tool=call["name"],
            ok=result["ok"],
            code=result["error"]["code"] if result["error"] else None,
            elapsed_ms=elapsed_ms,
        )

    def unknown(self, call: dict, result: dict) -> None:
        executed = self.store.record.calls.get(call['id'], {}).get('executed')
        self.store.record.calls[call['id']] = {
            **self._version(call),
            "call": call,
            "state": "unknown",
            "result": result,
            "executed": executed,
        }
        self.store.commit()

    def reject(self, call: dict, result: dict) -> None:
        self.store.record.calls[call['id']] = {
            **self._version(call),
            "call": call,
            "state": "failed",
            "result": result,
        }
        self.store.commit()

