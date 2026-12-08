"""由宿主等待已提交作业，在有终态结果时恢复模型循环。"""

import json
import time

from genesisai.shared.ids import uid


class JobWaitMixin:
    """仅接管前台依赖和模型明确查询的作业，不阻塞显式后台服务。"""

    def _track_job_wait(self, call, result):
        data = result.get("data") or {}
        if (call['name'] != 'read_job' and data.get('job_id') and result.get('ok')
                and data.get('status') in {'queued', 'running', 'stopping'}
                and not json.loads(call['arguments']).get('background') and not data.get('interaction')):
            # 失败后的决策放行仅针对旧依赖，新前台动作仍由宿主等待。
            self.store.record.run_runtime.pop('job_wait_bypass', None)
        if call['name'] == 'read_job' and data.get('job_id') and data.get('status') not in {None, 'queued', 'running', 'stopping'}:
            state = self.store.record.run_runtime
            delivered = state.setdefault('job_wait_delivered', [])
            if data['job_id'] not in delivered:
                delivered.append(data['job_id'])
            if not result.get('ok') or data['status'] != 'succeeded' or data.get('passed') is False:
                state['job_wait_bypass'] = True
        if (call["name"] == "read_job" and data.get("status") in {"queued", "running", "stopping"}
                and data.get("job_id") and not data.get("interaction")
                and not json.loads(call["arguments"]).get("input_id")):
            state = self.store.record.run_runtime
            state["job_wait_requests"] = list(dict.fromkeys([
                *state.get("job_wait_requests", []), data["job_id"],
            ]))
            state.pop("job_wait_bypass", None)

    def _await_pending_jobs(self):
        state = self.store.record.run_runtime
        if state.get("job_wait_bypass"):
            return False
        jobs = self.runtime.awaitable_jobs()
        if not jobs:
            state.pop("job_wait_visible", None)
            return False
        identities = [job["job_id"] for job in jobs]
        if state.get("job_wait_visible") != identities:
            state["job_wait_visible"] = identities
            self.on_event("job_wait", {"job_ids": identities, "status": "waiting"})
        if self._has_steering():
            # 用户补充必须先交给模型处理，不能被旧作业的等待挡住。
            state["job_wait_bypass"] = True
            return True
        finished = next((job for job in jobs if job["status"] not in {"queued", "running", "stopping"}), None)
        if finished:
            job_id = finished["job_id"]
            state.setdefault("job_wait_delivered", []).append(job_id)
            call = {"id": uid("collect"), "name": "read_job",
                    "arguments": json.dumps({"job_id": job_id, "output": True})}
            # 自动收取也遵循完整工具消息配对和执行账本，不伪造用户指令。
            self.store.record.messages.append({"role": "assistant", "content": None,
                                               "tool_calls": [call],
                                               "metadata": {"context_source": "job_collection"}})
            self.store.record.pending = [call]
            self.store.commit()
            self.on_event("job_wait", {"job_ids": [job_id], "status": "collecting"})
            return True
        # 返回主循环重新检查取消、插入消息和任务时限；此处不调用模型。
        time.sleep(.1)
        return True
