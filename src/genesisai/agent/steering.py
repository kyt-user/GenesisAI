"""在模型与工具的安全边界应用当前任务的补充要求。"""

from genesisai.shared.messages import content_text
from genesisai.shared.run_control import current_run, SteeringInterrupt, cancellation_requested


class SteeringMixin:
    def _steering_inbox(self):
        control = current_run.get()
        if control is None:
            return None
        inbox = control.inbox
        if inbox.run_id != self.store.record.run_id:
            raise ValueError('插入消息收件箱与当前任务不一致')
        return inbox

    def _has_steering(self):
        inbox = self._steering_inbox()
        return inbox is not None and bool(inbox.peek())

    def _seal_answer(self):
        """完成与投递原子裁决；已接收补充必须先交给运行循环。"""
        if cancellation_requested():
            raise KeyboardInterrupt
        inbox = self._steering_inbox()
        if inbox is not None and not inbox.seal_if_empty():
            raise SteeringInterrupt

    def _unknown_execution(self):
        return any(item.get('state') in {'started', 'unknown'} and not item.get('acknowledged')
                   for item in self.store.record.calls.values())

    def steer(self):
        """唤醒同一逻辑任务，不重建预算，不把补充当作回答或批准。"""
        d = self.store.record
        if d.status not in {'running', 'awaiting_input', 'awaiting_confirmation', 'interrupted'}:
            raise ValueError('当前没有可插入的运行')
        if not self._has_steering():
            raise ValueError('没有已接收的补充消息')
        if self._steering_inbox().closed:
            return self.status('interrupted', '上次运行已停止，补充已保存但未应用；请取消旧运行后重新提交。')
        if self._unknown_execution():
            return self.status('interrupted', '存在结果不确定的调用，补充已保存，核实前不会自动重做。')
        self._resume_clock(d)
        self.store.verify_sources()
        if self.machine.state == 'ready':
            self.machine.restart()
        if self.machine.state != 'execute':
            self.machine.transition('execute', 'user_steering')
        return self.drive()

    def _apply_steering(self):
        """先闭合旧工具批次，再按接收顺序写入用户消息并确认收件箱。"""
        inbox = self._steering_inbox()
        entries = inbox.peek() if inbox is not None else []
        if not entries:
            return None
        if inbox.closed:
            return self.status('interrupted', '上次运行已停止，补充已保存但未应用；请取消旧运行后重新提交。')
        d = self.store.record
        if self._unknown_execution():
            return self.status('interrupted', '存在结果不确定的调用，补充已保存，核实前不会自动重做。')
        self._resume_clock(d)
        # 已执行项沿用真实结果；未开始的剩余项只记录撤回，不伪造执行失败或成功。
        while d.pending:
            call = d.pending[0]
            prior = d.calls.get(call['id'], {})
            result = prior.get('result')
            withdrawn = result is None
            if withdrawn:
                result = self.runtime.withdraw(call)
            self.append_result(call, result, superseded=withdrawn)
        state = d.run_runtime
        applied = set(state.get('applied_steering', []))
        for item in entries:
            identity, request = item['id'], item['request']
            # 会话检查点与任务账本先于回执；重启后用同一编号幂等补齐回执。
            if identity in applied:
                inbox.ack([identity])
                continue
            text = request.text
            content = text
            if request.images:
                if not self.runtime.supports_images:
                    raise ValueError('当前模型不支持图片，补充附件已保存在收件箱中')
                if sum(p.storage_bytes for p in request.images) > self.context_budgeter.config.max_pending_image_bytes:
                    raise ValueError('补充附件超过内存配额，已保存在收件箱中')
                parts = [self.runtime.images.import_image(p) for p in request.images]
                content = ([{'type': 'text', 'text': text}] if text else []) + parts
            task = self.tasks.active_task()
            route = self.prompt.route(text, task, state)
            # 普通补充的默认路由目标不是修改指令，不能因此把草稿目标升回注册。
            capability_goal = route['capability_goal'] if 'capability_builder' in route['protocols'] else None
            task = self.tasks.add_instruction(
                text or content_text(content, images=True), instruction_id=identity,
                run_id=d.run_id, constraint_changes=route.get('constraint_updates', []),
                capability_goal=capability_goal)
            if capability_goal is not None:
                state['capability_goal'] = capability_goal
            state['constraints'] = self.tasks.effective_constraints(task, d.run_id)
            state['project_task_status'] = task['status']
            state['protocols'] = list(dict.fromkeys([*state.get('protocols', []), *route['protocols']]))
            state['capability_routes'] = sorted(set(state.get('capability_routes', [])) | set(route['capability_routes']))
            if route['profile'] != 'direct_answer':
                state['profile'] = route['profile']
            # 只读任务仍需实际读取；显式要求先讨论才暂停执行意图。
            state['execution_requested'] = bool(
                not route['discussion_only'] and (state.get('execution_requested') or route['execution_requested'])
            )
            # 保留动作指纹和失败次数，只撤掉旧行动的停止决定，让模型能选择新方法。
            for key in ('completion_candidate', 'response_issue', 'pending_intent', 'stalled_action'):
                state.pop(key, None)
            state.update(phase='explore', stop_reason=None, partial_response='')
            state['job_wait_bypass'] = True
            d.answer = ''
            d.messages.append({'role': 'user', 'content': content,
                               'metadata': {'steering_id': identity, 'run_id': d.run_id}})
            self._start_history_recall(text, steering=True)
            state.setdefault('applied_steering', []).append(identity)
            self.research.register_user_urls(text)
            if self.machine.state != 'execute':
                self.machine.transition('execute', 'user_steering', save=False)
            self.store.commit()
            applied.add(identity)
            inbox.ack([identity])
            self.run_logger.record('steering_applied', instruction_id=identity, run_id=d.run_id)
            self.on_event('steering', {'status': 'applied', 'ids': [identity], 'round': d.rounds})
        return None
