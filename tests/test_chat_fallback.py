import asyncio
import gzip
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from app.ai import Model, ModelUnavailable, connection_origin
from app.dialogs import direct_model_request
from app.store import Store
from tests import test_core as core


def answer(content='Рабочий ответ', calls=None):
    return httpx.Response(200, json={'choices': [{'message': {'content': content, 'tool_calls': calls},
                                                 'finish_reason': 'tool_calls' if calls else 'stop'}]})


class ChatFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        env = patch.dict(os.environ, {'ALISA_AI_KEY': '', 'ALISA_AI_KEY_HOST': ''})
        env.start(); self.addCleanup(env.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name))
        self.store.update_settings({'ai_base_url': 'https://primary.example.com/v1', 'ai_model': 'primary-model'})
        self.store.update_secrets({'ai_key': 'primary-secret', 'ai_key_host': 'primary.example.com'})
        self.store.upsert_contact(10, 'Оля')
        self.model = Model(self.store)
        await self.model.http.aclose()
        self.calls = []
        self.backup()

    async def asyncTearDown(self):
        await self.model.close()
        self.store.close(); self.tmp.cleanup()

    def backup(self, id='backup', *, enabled=True, base=None, key=None, model='backup-model'):
        base = base or 'https://' + id + '.example.com/v1'
        row = dict(id=id, name=id, enabled=enabled, base_url=base, model=model)
        self.store.update_settings({'ai_fallbacks': self.store.settings()['ai_fallbacks'] + [row]})
        keys = self.store.secrets().get('ai_fallback_keys', {})
        keys[id] = {'key': key or id + '-secret', 'origin': list(connection_origin(base))}
        self.store.update_secrets({'ai_fallback_keys': keys})
        return row

    def transport(self, handler):
        async def dispatch(request):
            self.calls.append(request)
            result = handler(request)
            return await result if asyncio.iscoroutine(result) else result
        self.model.http = httpx.AsyncClient(transport=httpx.MockTransport(dispatch))

    async def test_primary_success_does_not_send_to_reserves(self):
        self.transport(lambda request: answer())
        await self.model.completion([{'role': 'user', 'content': 'Привет'}])
        self.assertEqual([r.url.host for r in self.calls], ['primary.example.com'])
        self.assertEqual(self.model.status()['active_id'], 'primary')

    async def test_monitor_tries_catalog_models_before_sending_real_chat(self):
        self.store.update_settings({'ai_fallbacks': []})
        settings = self.store.settings()

        def handler(request):
            self.assertEqual(request.url.host, 'primary.example.com')
            self.assertEqual(request.headers['authorization'], 'Bearer primary-secret')
            if request.url.path.endswith('/models'):
                return httpx.Response(200, json={'data': [{'id': name} for name in
                    ['primary-model', 'a-broken', 'b-working']]})
            payload = json.loads(request.content)
            if payload['model'] != 'b-working':
                return httpx.Response(404)
            if 'DARYAOK' in payload['messages'][0]['content']:
                self.assertIn('tools', payload)
                return answer('DARYAOK')
            return answer()

        self.transport(handler)
        await self.model.maintain_chat_connection()
        self.assertEqual(self.model.status()['active_id'], 'discovered')
        self.assertEqual(self.store.settings(), settings)
        self.assertNotIn('private text', ''.join(r.content.decode() for r in self.calls))
        self.assertEqual((await self.model.completion([{'role': 'user', 'content': 'private text'}]))['content'],
                         'Рабочий ответ')
        self.assertEqual(json.loads(self.calls[-1].content)['model'], 'b-working')

    async def test_monitor_recovers_primary_without_an_incoming_message(self):
        self.transport(lambda request: httpx.Response(503) if request.url.host == 'primary.example.com'
                       else answer('DARYAOK'))
        await self.model.maintain_chat_connection()
        self.assertEqual(self.model.status()['active_id'], 'backup')
        primary = self.model.configured_connections()[0]
        self.model.provider_health[primary['signature']]['retry_at'] = time.time() - 1
        self.transport(lambda request: answer('DARYAOK'))
        await self.model.maintain_chat_connection()
        self.assertEqual(self.model.status()['active_id'], 'primary')
        self.assertEqual([r.url.host for r in self.calls],
                         ['primary.example.com', 'backup.example.com', 'primary.example.com'])

    async def test_fallback_is_recorded_only_for_current_direct_request(self):
        self.store.direct_request(-100123, 1, 'Ожидание модели')
        self.store.direct_request(-100123, 2, 'В очереди')
        self.transport(lambda request: httpx.Response(503) if request.url.host == 'primary.example.com' else answer())
        token = direct_model_request.set((-100123, 1, asyncio.current_task()))
        try:
            await self.model.completion([{'role': 'user', 'content': 'Привет'}])
        finally:
            direct_model_request.reset(token)
        timings = self.store.rows('SELECT model_ms,reserve_ms FROM direct_requests ORDER BY message_id')
        self.assertGreater(timings[0]['model_ms'], 0)
        self.assertGreater(timings[0]['reserve_ms'], 0)
        self.assertIsNone(timings[1]['model_ms'])
        self.assertEqual(self.store.rows('SELECT fallback FROM direct_requests ORDER BY message_id'),
                         [{'fallback': 1}, {'fallback': 0}])

    async def test_http_failures_immediately_try_backup_with_same_context(self):
        messages = [{'role': 'system', 'content': 'Характер Дарьи'}, {'role': 'user', 'content': 'Привет'}]
        before = self.store.settings()
        for status in [401, 402, 403, 404, 413, 429, 500, 502, 503, 504]:
            with self.subTest(status=status):
                self.calls.clear(); self.model.provider_health.clear()
                self.transport(lambda request: httpx.Response(status) if request.url.host == 'primary.example.com' else answer())
                result = await self.model.completion(messages)
                self.assertEqual(result['content'], 'Рабочий ответ')
                self.assertEqual(len(self.calls), 2)
                first, second = [json.loads(r.content) for r in self.calls]
                self.assertEqual(first['messages'], second['messages'])
                self.assertEqual(first['tools'], second['tools'])
                self.assertEqual(self.calls[1].headers['authorization'], 'Bearer backup-secret')
                self.assertEqual(self.store.settings(), before)

    async def test_network_failure_switches_without_repeating_primary(self):
        def handler(request):
            if request.url.host == 'primary.example.com':
                raise httpx.ReadTimeout('Unavailable', request=request)
            return answer()
        self.transport(handler)
        await self.model.completion([])
        self.assertEqual(len(self.calls), 2)

    async def test_retired_chat_endpoint_uses_responses_and_remembers_its_mode(self):
        def handler(request):
            if request.url.path.endswith('/chat/completions'):
                return httpx.Response(410, json={'error': {'code': 'endpoint_gone',
                    'message': 'Use the Responses API: POST /v1/responses'}})
            payload = json.loads(request.content)
            self.assertEqual(payload['input'], [{'role': 'user', 'content': 'Привет'}])
            return httpx.Response(200, json={'object': 'response', 'status': 'completed', 'output': [
                {'type': 'message', 'content': [{'type': 'output_text', 'text': 'Готова'}]}]})
        self.transport(handler)
        messages = [{'role': 'user', 'content': 'Привет'}]
        self.assertEqual((await self.model.completion(messages, with_tools=False))['content'], 'Готова')
        await self.model.completion(messages, with_tools=False)
        self.assertEqual([r.url.path for r in self.calls], ['/v1/chat/completions', '/v1/responses', '/v1/responses'])
        self.assertEqual(self.model.status()['active_id'], 'primary')

    async def test_unrelated_gone_error_switches_to_backup(self):
        self.transport(lambda request: httpx.Response(410, json={'error': {'code': 'endpoint_gone', 'message': 'Resource gone'}})
                       if request.url.host == 'primary.example.com' else answer())
        await self.model.completion([])
        self.assertEqual([r.url.host for r in self.calls], ['primary.example.com', 'backup.example.com'])

    async def test_compressed_responses_are_translated_without_reusing_wire_encoding(self):
        self.model.api_modes['https://primary.example.com/v1'] = 'responses'
        content = gzip.compress(json.dumps({'object': 'response', 'status': 'completed', 'output': [
            {'type': 'message', 'content': [{'type': 'output_text', 'text': 'Готова'}]}]}).encode())
        self.transport(lambda request: httpx.Response(200, content=content, headers={
            'Content-Encoding': 'gzip', 'Content-Length': str(len(content)), 'Content-Type': 'application/json'}))
        result = await self.model.completion([], with_tools=False)
        self.assertEqual(result['content'], 'Готова')
        self.assertEqual(len(self.calls), 1)

    async def test_responses_temperature_negotiation_preserves_json_and_tools_and_is_model_specific(self):
        def handler(request):
            if request.url.path.endswith('/chat/completions'):
                return httpx.Response(410, json={'error': {'code': 'endpoint_gone', 'message': 'Responses API only'}})
            payload = json.loads(request.content)
            if 'temperature' in payload:
                return httpx.Response(400, json={'error': {'param': 'temperature',
                    'message': "Unsupported parameter: 'temperature' is not supported with this model."}})
            self.assertEqual(payload['instructions'], 'Верни JSON')
            self.assertEqual([item for item in payload['input'] if item.get('role') == 'user'],
                             [{'role': 'user', 'content': 'Привет'}])
            self.assertEqual(payload['text']['format'], {'type': 'json_object'})
            self.assertTrue(payload['tools'])
            return httpx.Response(200, json={'object': 'response', 'status': 'completed', 'output': [
                {'type': 'message', 'content': [{'type': 'output_text', 'text': '{"ready":true}'}]}]})
        self.transport(handler)
        messages = [{'role': 'system', 'content': 'Верни JSON'}, {'role': 'user', 'content': 'Привет'}]
        for _ in range(2):
            self.assertEqual(json.loads((await self.model.completion(messages, json_object=True))['content']), {'ready': True})
        self.store.update_settings({'ai_model': 'another-model'})
        await self.model.completion(messages, json_object=True)
        response_payloads = [json.loads(r.content) for r in self.calls if r.url.path.endswith('/responses')]
        self.assertEqual(['temperature' in p for p in response_payloads], [True, False, False, True, False])
        self.assertEqual(messages, [{'role': 'system', 'content': 'Верни JSON'}, {'role': 'user', 'content': 'Привет'}])
        self.assertTrue(all(r.url.host == 'primary.example.com' for r in self.calls))

    async def test_tool_results_survive_switch_to_chat_or_responses_without_foreign_reasoning(self):
        output = [{'type': 'reasoning', 'encrypted_content': 'primary-opaque-state'},
                  {'type': 'function_call', 'call_id': 'remember-once', 'name': 'remember',
                   'arguments': '{"key":"music","value":"Джаз"}'}]
        self.store.message(10, 'user', 'Запомни, что я люблю джаз', 50)
        for mode in ('chat', 'responses'):
            with self.subTest(mode=mode):
                self.calls.clear(); self.model.provider_health.clear()
                self.model.api_modes = {'https://primary.example.com/v1': 'responses'}
                if mode == 'responses': self.model.api_modes['https://backup.example.com/v1'] = mode
                def handler(request):
                    payload = json.loads(request.content)
                    if request.url.host == 'primary.example.com':
                        if any(item.get('type') == 'function_call_output' for item in payload['input']):
                            self.assertTrue(any(item.get('type') == 'reasoning' for item in payload['input']))
                            return httpx.Response(503)
                        return httpx.Response(200, json={'object': 'response', 'status': 'completed', 'output': output})
                    if mode == 'chat':
                        self.assertTrue(all(not any(k.startswith('_responses') for k in item) for item in payload['messages']))
                        result = next(item for item in payload['messages'] if item['role'] == 'tool')
                        self.assertEqual(result['tool_call_id'], 'remember-once')
                        self.assertEqual(json.loads(result['content']), {'saved': True})
                        return answer()
                    self.assertFalse(any(item.get('type') == 'reasoning' for item in payload['input']))
                    result = next(item for item in payload['input'] if item.get('type') == 'function_call_output')
                    self.assertEqual(result['call_id'], 'remember-once')
                    self.assertEqual(json.loads(result['output']), {'saved': True})
                    return httpx.Response(200, json={'object': 'response', 'status': 'completed', 'output': [
                        {'type': 'message', 'content': [{'type': 'output_text', 'text': 'Рабочий ответ'}]}]})
                self.transport(handler)
                execute = AsyncMock(return_value={'saved': True})
                self.assertEqual(await self.model.run(10, execute), 'Рабочий ответ')
                execute.assert_awaited_once_with('remember', {'key': 'music', 'value': 'Джаз'})
                self.assertEqual([r.url.host for r in self.calls], ['primary.example.com', 'primary.example.com', 'backup.example.com'])

    async def test_failed_responses_gateway_switches_to_backup_with_original_messages(self):
        def handler(request):
            if request.url.host != 'primary.example.com': return answer()
            if request.url.path.endswith('/chat/completions'):
                return httpx.Response(410, json={'error': {'code': 'endpoint_gone', 'message': 'Responses API only'}})
            return httpx.Response(503)
        self.transport(handler)
        messages = [{'role': 'system', 'content': 'Дарья'}, {'role': 'user', 'content': 'Привет'}]
        await self.model.completion(messages)
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(json.loads(self.calls[-1].content)['messages'], messages)

    async def test_empty_and_malformed_replies_switch_before_tool_execution(self):
        invalid = [answer(''), answer(None), httpx.Response(200, json={}),
                   answer(None, [{'id': 'one', 'function': {'name': 'remember', 'arguments': '[]'}}]),
                   answer(None, [{'id': 'one', 'function': {'name': 'invented_tool', 'arguments': '{}'}}]),
                   answer(None, [{'id': 'one', 'function': {'name': 'remember', 'arguments': '{}'}}] * 2)]
        for response in invalid:
            with self.subTest(response=response.text):
                self.calls.clear(); self.model.provider_health.clear()
                self.transport(lambda request: response if request.url.host == 'primary.example.com' else answer())
                self.assertEqual((await self.model.completion([]))['content'], 'Рабочий ответ')
                self.assertEqual(len(self.calls), 2)

    async def test_invalid_json_switches_and_fenced_object_is_normalized(self):
        self.transport(lambda request: answer('not JSON') if request.url.host == 'primary.example.com'
                       else answer('```json\n{"reply":true}\n```'))
        message = await self.model.completion([], with_tools=False, json_object=True)
        self.assertEqual(json.loads(message['content']), {'reply': True})
        self.assertEqual(len(self.calls), 2)

    async def test_tool_is_executed_once_and_result_stays_in_followup_context(self):
        tool_call = {'id': 'remember-once', 'type': 'function',
                     'function': {'name': 'remember', 'arguments': '{"key":"music","value":"Джаз"}'}}
        def handler(request):
            if request.url.host == 'primary.example.com': return httpx.Response(503)
            payload = json.loads(request.content)
            return answer() if any(m['role'] == 'tool' for m in payload['messages']) else answer(None, [tool_call])
        self.transport(handler)
        self.store.message(10, 'user', 'Запомни, что я люблю джаз', 50)
        execute = AsyncMock(return_value={'saved': True})
        self.assertEqual(await self.model.run(10, execute), 'Рабочий ответ')
        execute.assert_awaited_once_with('remember', {'key': 'music', 'value': 'Джаз'})
        self.assertEqual([r.url.host for r in self.calls], ['primary.example.com', 'backup.example.com', 'backup.example.com'])
        self.assertTrue(any(m['role'] == 'tool' and m['tool_call_id'] == 'remember-once'
                            for m in json.loads(self.calls[-1].content)['messages']))

    async def test_failed_primary_is_skipped_until_cooldown_then_recovers(self):
        self.transport(lambda request: httpx.Response(503) if request.url.host == 'primary.example.com' else answer())
        await self.model.completion([]); await self.model.completion([])
        self.assertEqual([r.url.host for r in self.calls], ['primary.example.com', 'backup.example.com', 'backup.example.com'])
        primary = self.model.configured_connections()[0]
        self.model.provider_health[primary['signature']]['retry_at'] = time.time() - 1
        self.transport(lambda request: answer('Основной восстановился'))
        await self.model.completion([])
        self.assertEqual(self.calls[-1].url.host, 'primary.example.com')
        self.assertEqual(self.model.status()['active_id'], 'primary')

    async def test_key_rotation_does_not_keep_old_failure_cooldown(self):
        self.transport(lambda request: httpx.Response(401) if request.url.host == 'primary.example.com' else answer())
        await self.model.completion([])
        self.store.update_secrets({'ai_key': 'rotated-secret'})
        self.transport(lambda request: answer())
        await self.model.completion([])
        self.assertEqual(self.calls[-1].headers['authorization'], 'Bearer rotated-secret')
        self.assertEqual(self.model.status()['active_id'], 'primary')

    async def test_all_unavailable_wait_without_sending_new_requests(self):
        self.transport(lambda request: httpx.Response(429, headers={'Retry-After': '60'}))
        with self.assertRaises(ModelUnavailable) as first:
            await self.model.completion([])
        self.assertGreater(first.exception.retry_after, 50)
        self.assertEqual(len(self.calls), 2)
        with self.assertRaises(ModelUnavailable): await self.model.completion([])
        self.assertEqual(len(self.calls), 2)
        status = self.model.status()
        self.assertIsNone(status['active_id'])
        self.assertIn('недоступны', status['status'])
        self.assertNotIn('primary-secret', json.dumps(status))
        self.assertNotIn('backup-secret', json.dumps(status))

    async def test_missing_primary_key_uses_configured_backup(self):
        self.store.update_secrets({'ai_key': ''})
        self.transport(lambda request: answer())
        self.assertTrue(self.model.status()['configured'])
        self.assertFalse(self.model.status()['primary_configured'])
        await self.model.completion([])
        self.assertEqual([r.url.host for r in self.calls], ['backup.example.com'])

    async def test_disabled_fallbacks_preserve_original_primary_retries(self):
        self.store.update_settings({'ai_fallback_enabled': False})
        self.transport(lambda request: httpx.Response(503))
        with patch('app.ai.asyncio.sleep', new=AsyncMock()):
            with self.assertRaises(ModelUnavailable): await self.model.completion([])
        self.assertEqual([r.url.host for r in self.calls], ['primary.example.com'] * 3)

    async def test_identical_connection_is_not_sent_twice(self):
        duplicate = self.backup('duplicate', base='https://primary.example.com/v1', key='primary-secret', model='primary-model')
        self.store.update_settings({'ai_fallbacks': [duplicate, self.store.settings()['ai_fallbacks'][0]]})
        self.transport(lambda request: httpx.Response(503) if request.url.host == 'primary.example.com' else answer())
        await self.model.completion([])
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.model.status()['fallback_count'], 1)

    async def test_explicit_probe_does_not_hide_failure_with_another_connection(self):
        self.transport(lambda request: httpx.Response(401))
        with self.assertRaises(ValueError):
            await self.model.completion([], overrides={'fallback_id': 'backup'})
        self.assertEqual([r.url.host for r in self.calls], ['backup.example.com'])

    async def test_last_backup_gets_time_even_when_three_providers_hang(self):
        self.backup('second'); self.backup('last')
        async def handler(request):
            if request.url.host == 'last.example.com': return answer()
            await asyncio.Future()
        self.transport(handler)
        with patch('app.ai.MAX_CHAT_SECONDS', 0.2), patch('app.ai.MAX_PROVIDER_SECONDS', 0.2):
            self.assertEqual((await self.model.completion([]))['content'], 'Рабочий ответ')
        self.assertEqual(len(self.calls), 4)

    async def test_last_working_backup_can_use_the_remaining_reply_budget(self):
        async def handler(request):
            if request.url.host == 'primary.example.com': return httpx.Response(503)
            await asyncio.sleep(0.03)
            return answer()
        self.transport(handler)
        with patch('app.ai.MAX_CHAT_SECONDS', 0.3), patch('app.ai.MAX_PROVIDER_SECONDS', 0.01):
            self.assertEqual((await self.model.completion([]))['content'], 'Рабочий ответ')
        self.assertEqual(self.model.status()['active_id'], 'backup')

    async def test_cancelled_request_does_not_start_a_backup_or_mark_provider_bad(self):
        started = asyncio.Event()
        async def handler(request):
            started.set(); await asyncio.Future()
        self.transport(handler)
        task = asyncio.create_task(self.model.completion([]))
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError): await task
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.model.provider_health, {})

    async def test_background_timeout_does_not_pause_a_working_chat_provider(self):
        def handler(request):
            if (request.url.host == 'primary.example.com'
                    and json.loads(request.content)['messages'][0]['content'] == 'background'):
                raise httpx.ReadTimeout('Background request timed out', request=request)
            return answer()
        self.transport(handler)
        await self.model.completion([{'role': 'user', 'content': 'background'}], background=True)
        self.assertIsNone(self.model.status()['active_id'])
        self.assertNotIn(self.model.configured_connections()[0]['signature'], self.model.provider_health)
        await self.model.completion([{'role': 'user', 'content': 'Привет'}])
        self.assertEqual([r.url.host for r in self.calls],
                         ['primary.example.com', 'backup.example.com', 'primary.example.com'])
        self.assertEqual(self.model.status()['active_id'], 'primary')

    async def test_all_background_timeouts_leave_chat_providers_available(self):
        def handler(request):
            if json.loads(request.content)['messages'][0]['content'] == 'background':
                raise httpx.ReadTimeout('Background request timed out', request=request)
            return answer()
        self.transport(handler)
        with self.assertRaises(ModelUnavailable):
            await self.model.completion([{'role': 'user', 'content': 'background'}], background=True)
        self.assertEqual(self.model.provider_health, {})
        self.assertEqual((await self.model.completion([{'role': 'user', 'content': 'Привет'}]))['content'],
                         'Рабочий ответ')
        self.assertEqual(self.calls[-1].url.host, 'primary.example.com')

    async def test_invalid_background_json_does_not_block_ordinary_text_replies(self):
        def handler(request):
            if json.loads(request.content).get('response_format'):
                return answer('Это не JSON' if request.url.host == 'primary.example.com' else '{"ready":true}')
            return answer()
        self.transport(handler)
        await self.model.completion([{'role': 'user', 'content': 'Верни JSON'}],
                                    with_tools=False, json_object=True, background=True)
        await self.model.completion([{'role': 'user', 'content': 'Привет'}])
        self.assertEqual(self.calls[-1].url.host, 'primary.example.com')
        self.assertEqual(self.model.status()['active_id'], 'primary')

    async def test_background_upstream_rate_limit_still_pauses_shared_provider(self):
        self.transport(lambda request: httpx.Response(429, headers={'Retry-After': '60'})
                       if request.url.host == 'primary.example.com' else answer())
        await self.model.completion([{'role': 'user', 'content': 'background'}], background=True)
        await self.model.completion([{'role': 'user', 'content': 'Привет'}])
        self.assertEqual([r.url.host for r in self.calls],
                         ['primary.example.com', 'backup.example.com', 'backup.example.com'])
        self.assertEqual(self.model.status()['active_id'], 'backup')


class ChatFallbackApiTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        monitor = patch('app.runtime.Runtime.monitor_chat_connection', new_callable=AsyncMock)
        monitor.start()
        self.addCleanup(monitor.stop)
        await core.ApiTests.asyncSetUp(self)

    asyncTearDown = core.ApiTests.asyncTearDown
    login = core.ApiTests.login
    mock_model_http = core.ApiTests.mock_model_http

    async def configure(self, fallbacks=None, **options):
        payload = {'base_url': 'https://primary.example.com/v1', 'model': 'primary-model', 'key': 'primary-secret'} | options
        if fallbacks is not None: payload['fallbacks'] = fallbacks
        return await self.client.post('/api/ai/config', json=payload)

    def backup(self, name='backup', **options):
        return {'name': name, 'base_url': 'https://' + name + '.example.com/v1', 'model': 'backup-model',
                'key': name + '-secret'} | options

    async def test_save_and_reorder_blank_keys_preserves_credentials_without_exposure(self):
        await self.login()
        response = await self.configure([self.backup(name) for name in ('backup', 'second', 'third', 'fourth')])
        self.assertEqual(response.status_code, 200, response.text)
        state = (await self.client.get('/api/status')).json()
        self.assertEqual(state['ai']['fallback_count'], 4)
        self.assertNotIn('primary-secret', json.dumps(state))
        self.assertNotIn('backup-secret', json.dumps(state))
        rows = state['settings']['ai_fallbacks']
        saved = self.app.state.store.secrets()
        response = await self.configure(list(reversed(rows)), key='')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.app.state.store.secrets(), saved)
        self.assertEqual(self.app.state.store.settings()['ai_fallbacks'], list(reversed(rows)))
        self.assertEqual((Path(self.tmp.name) / 'secrets.json').stat().st_mode & 0o777, 0o600)

    async def test_omitting_fallback_fields_keeps_existing_connections(self):
        await self.login(); await self.configure([self.backup()])
        before = self.app.state.store.settings()['ai_fallbacks']
        self.assertEqual((await self.configure(key='')).status_code, 200)
        self.assertEqual(self.app.state.store.settings()['ai_fallbacks'], before)

    async def test_removed_or_cleared_reserve_key_is_deleted(self):
        await self.login(); await self.configure([self.backup(), self.backup('second')])
        rows = self.app.state.store.settings()['ai_fallbacks']
        self.assertEqual((await self.configure([rows[0] | {'clear_key': True}], key='')).status_code, 200)
        self.assertEqual(self.app.state.store.secrets()['ai_fallback_keys'], {})
        state = (await self.client.get('/api/status')).json()
        self.assertEqual(state['ai']['fallback_count'], 0)

    async def test_invalid_reserve_never_partially_saves_primary_or_keys(self):
        await self.login(); await self.configure([self.backup()])
        db = self.app.state.store; before = (db.settings(), db.secrets())
        row = db.settings()['ai_fallbacks'][0]
        invalid = [[row, row], [self.backup(id='does-not-exist')],
                   [self.backup(key='new\nsecret')], [self.backup(model='   ')],
                   [self.backup(key='new-secret', clear_key=True)]]
        for rows in invalid:
            with self.subTest(rows=rows):
                response = await self.configure(rows, key='changed-primary-secret')
                self.assertEqual(response.status_code, 400, response.text)
                self.assertEqual((db.settings(), db.secrets()), before)
        self.assertEqual((await self.configure([self.backup(str(i)) for i in range(5)])).status_code, 422)

    async def test_changed_origin_does_not_receive_saved_reserve_key(self):
        await self.login(); await self.configure([self.backup()])
        row = self.app.state.store.settings()['ai_fallbacks'][0]
        self.assertEqual((await self.configure([row | {'base_url': 'https://another.example.com/v1'}], key='')).status_code, 200)
        self.assertEqual(self.app.state.store.secrets()['ai_fallback_keys'], {})
        self.assertEqual((await self.client.get('/api/status')).json()['ai']['fallback_count'], 0)

    async def test_reserve_probe_and_model_list_use_its_saved_key_and_address(self):
        await self.login(); await self.configure([self.backup()])
        id = self.app.state.store.settings()['ai_fallbacks'][0]['id']
        seen = []
        def handler(request):
            seen.append(request)
            self.assertEqual(request.url.host, 'backup.example.com')
            self.assertEqual(request.headers['authorization'], 'Bearer backup-secret')
            return httpx.Response(200, json={'data': [{'id': 'backup-model'}]}) if request.url.path.endswith('/models') else answer('готова')
        await self.mock_model_http(handler)
        self.assertEqual((await self.client.post('/api/ai/test', json={'fallback_id': id})).status_code, 200)
        models = await self.client.post('/api/ai/models', json={'fallback_id': id})
        self.assertEqual(models.status_code, 200, models.text)
        self.assertEqual(models.json()['selected'], 'backup-model')
        self.assertEqual(len(seen), 2)

    async def test_failed_individual_probe_never_calls_other_connections(self):
        await self.login(); await self.configure([self.backup()])
        id = self.app.state.store.settings()['ai_fallbacks'][0]['id']
        seen = []
        def handler(request):
            seen.append(request)
            return httpx.Response(401, json={'error': {'message': 'backup-secret'}})
        await self.mock_model_http(handler)
        response = await self.client.post('/api/ai/test', json={'fallback_id': id})
        self.assertEqual(response.status_code, 400)
        self.assertEqual([r.url.host for r in seen], ['backup.example.com'])
        self.assertNotIn('backup-secret', response.text)

    async def test_saved_chat_probe_returns_the_working_reserve(self):
        await self.login(); await self.configure([self.backup()])
        await self.mock_model_http(lambda request: httpx.Response(503) if request.url.host == 'primary.example.com' else answer('готова'))
        response = await self.client.post('/api/ai/chat-test', json={})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['ai']['active_name'], 'backup')
        self.assertEqual(response.json()['answer'], 'готова')

    async def test_can_enable_with_only_a_working_reserve_configured(self):
        await self.login()
        with patch.dict(os.environ, {'ALISA_AI_KEY': ''}):
            await self.configure([self.backup()], key='')
            self.app.state.runtime.telegram.ready = lambda: True
            response = await self.client.patch('/api/settings', json={'enabled': True})
            self.assertEqual(response.status_code, 200, response.text)

    async def test_unknown_reserve_probe_cannot_fall_back_to_primary(self):
        await self.login(); await self.configure([self.backup()])
        seen = []
        await self.mock_model_http(lambda request: seen.append(request) or answer())
        response = await self.client.post('/api/ai/test', json={'fallback_id': 'missing'})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(seen, [])
