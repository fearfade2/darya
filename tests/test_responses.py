import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from app.ai import Model, ModelUnavailable
from app.store import Store


class ResponsesTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name))
        self.store.update_settings({'ai_base_url': 'https://api.xingchiapi.com/v1',
                                    'ai_model': 'gpt-6.1-sol'})
        self.store.update_secrets({'ai_key': 'test-key', 'ai_key_host': 'api.xingchiapi.com'})
        self.store.upsert_contact(10, 'Оля')
        self.model = Model(self.store)
        await self.model.http.aclose()
        self.requests = []

    async def asyncTearDown(self):
        await self.model.close()
        self.store.close()
        self.tmp.cleanup()

    def transport(self, replies):
        def handler(request):
            self.requests.append(request)
            reply = replies[min(len(self.requests) - 1, len(replies) - 1)]
            if isinstance(reply, Exception):
                raise reply
            return reply
        self.model.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    @staticmethod
    def response(text='Привет, Оля!', *, output=None, status='completed', **extra):
        output = output if output is not None else [
            {'id': 'msg_1', 'type': 'message', 'role': 'assistant', 'status': 'completed',
             'content': [{'type': 'output_text', 'text': text, 'annotations': []}]}]
        return httpx.Response(200, json={'object': 'response', 'status': status,
                                        'output': output, **extra})

    @staticmethod
    def tool_output(name='remember', arguments='{"key":"music","value":"rock"}'):
        return [
            {'id': 'rs_1', 'type': 'reasoning', 'summary': [], 'encrypted_content': 'opaque-state'},
            {'id': 'fc_1', 'type': 'function_call', 'status': 'completed',
             'call_id': 'call_1', 'name': name, 'arguments': arguments}]

    async def test_provider_receives_character_and_history_with_correct_auth(self):
        self.transport([self.response()])
        messages = [{'role': 'system', 'content': 'Ты Дарья, отвечай по-русски.'},
                    {'role': 'user', 'content': 'Люблю рок'},
                    {'role': 'assistant', 'content': 'Я запомнила'},
                    {'role': 'developer', 'content': 'Пиши кратко'},
                    {'role': 'user', 'content': 'Даша привет'}]
        result = await self.model.completion(messages, with_tools=False)
        self.assertEqual(result['content'], 'Привет, Оля!')
        request = self.requests[0]
        self.assertEqual(str(request.url), 'https://api.xingchiapi.com/v1/responses')
        self.assertEqual(request.headers['Authorization'], 'Bearer test-key')
        self.assertEqual(request.headers['User-Agent'], 'codex_cli_rs/0.166.0')
        payload = json.loads(request.content)
        self.assertIn('Ты Дарья', payload['instructions'])
        self.assertIn('Пиши кратко', payload['instructions'])
        self.assertEqual([m['content'] for m in payload['input']],
                         ['Люблю рок', 'Я запомнила', 'Даша привет'])
        self.assertFalse(payload['store'])
        self.assertIn('reasoning.encrypted_content', payload['include'])

    async def test_tools_keep_reasoning_and_ids_and_execute_once_after_retry(self):
        output = self.tool_output()
        self.transport([httpx.Response(503), self.response(output=output),
                        self.response('Запомнила твой любимый жанр')])
        execute = AsyncMock(return_value={'ok': True})
        with patch('app.ai.asyncio.sleep', new_callable=AsyncMock):
            result = await self.model.run(10, execute)
        self.assertEqual(result, 'Запомнила твой любимый жанр')
        execute.assert_awaited_once_with('remember', {'key': 'music', 'value': 'rock'})
        follow = json.loads(self.requests[-1].content)
        self.assertEqual(follow['input'][-3:-1], output)
        self.assertEqual(follow['input'][-1]['call_id'], 'call_1')
        self.assertEqual(json.loads(follow['input'][-1]['output']), {'ok': True})
        self.assertTrue(all(tool['type'] == 'function' and tool['strict'] is False
                            for tool in follow['tools']))

    async def test_invalid_sticker_arguments_preserve_state_for_repair(self):
        output = self.tool_output('reply_with_sticker', '{}')
        self.transport([self.response(output=output), self.response('Привет!')])
        execute = AsyncMock()
        self.assertEqual(await self.model.run(10, execute), 'Привет!')
        execute.assert_not_awaited()
        follow = json.loads(self.requests[-1].content)
        self.assertEqual(follow['input'][-3:-1], output)
        self.assertIn('error', json.loads(follow['input'][-1]['output']))

    async def test_gateway_json_decisions_use_a_prompt_and_preserve_images(self):
        self.transport([self.response('{"color":"red"}')])
        result = await self.model.completion([
            {'role': 'user', 'content': [
                {'type': 'text', 'text': 'Ответь JSON: какого цвета картинка?'},
                {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,aW1hZ2U=',
                                                   'detail': 'low'}}]}],
            with_tools=False, json_object=True, temperature=0)
        self.assertEqual(json.loads(result['content']), {'color': 'red'})
        payload = json.loads(self.requests[0].content)
        self.assertNotIn('text', payload)
        self.assertIn('корректный JSON-объект', payload['instructions'])
        self.assertEqual(payload['temperature'], 0)
        self.assertEqual(payload['input'][0]['content'][1],
                         {'type': 'input_image', 'image_url': 'data:image/png;base64,aW1hZ2U=',
                          'detail': 'low'})

    async def test_other_responses_providers_keep_native_json_mode(self):
        self.store.update_settings({'ai_base_url': 'https://example.test/v1'})
        self.store.update_secrets({'ai_key_host': 'example.test'})
        self.model.api_modes['https://example.test/v1'] = 'responses'
        self.transport([self.response('{"reply":true}')])
        result = await self.model.completion([{'role': 'user', 'content': 'Верни JSON.'}],
                                             with_tools=False, json_object=True)
        self.assertEqual(json.loads(result['content']), {'reply': True})
        self.assertEqual(json.loads(self.requests[0].content)['text']['format'], {'type': 'json_object'})

    async def test_native_json_mode_accepts_json_instruction_from_system_message(self):
        self.store.update_settings({'ai_base_url': 'https://example.test/v1'})
        self.store.update_secrets({'ai_key_host': 'example.test'})
        self.model.api_modes['https://example.test/v1'] = 'responses'

        async def handler(request):
            payload = json.loads(request.content)
            if not any('json' in str(item.get('content', '')).lower() for item in payload['input']):
                return httpx.Response(400, json={'error': {'param': 'input',
                    'message': "Response input messages must contain the word 'json'."}})
            self.requests.append(request)
            return self.response('{"ready":true}')

        await self.model.http.aclose()
        self.model.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        result = await self.model.completion([
            {'role': 'system', 'content': 'Верни только JSON-объект.'},
            {'role': 'user', 'content': 'Верни ровно {"ready":true}'}],
            with_tools=False, json_object=True)
        self.assertEqual(json.loads(result['content']), {'ready': True})
        payload = json.loads(self.requests[0].content)
        self.assertEqual(payload['instructions'], 'Верни только JSON-объект.')
        self.assertEqual(payload['input'][-1], {'role': 'user', 'content': 'Верни ровно {"ready":true}'})

    async def test_upstream_400_is_retried_before_any_tool_runs(self):
        self.transport([httpx.Response(400, json={'error': {'type': 'upstream_error',
                                                        'message': 'private-provider-detail'}}),
                        self.response(output=self.tool_output()), self.response('Запомнила')])
        execute = AsyncMock(return_value={'ok': True})
        with patch('app.ai.asyncio.sleep', new_callable=AsyncMock):
            self.assertEqual(await self.model.run(10, execute), 'Запомнила')
        execute.assert_awaited_once()
        self.assertEqual(len(self.requests), 3)

    async def test_repeated_upstream_400_is_deferred_without_leaking_provider_details(self):
        self.transport([httpx.Response(400, json={'error': {'type': 'upstream_error',
                                                        'message': 'private-provider-detail'}})])
        with patch('app.ai.asyncio.sleep', new_callable=AsyncMock):
            with self.assertRaises(ModelUnavailable) as error:
                await self.model.completion([], with_tools=False)
        self.assertEqual(error.exception.status_code, 400)
        self.assertNotIn('private-provider-detail', str(error.exception))
        self.assertEqual(len(self.requests), 3)

    async def test_explicitly_disabled_chat_switches_and_keeps_provider_headers_separate(self):
        self.store.update_settings({'ai_base_url': 'https://example.test/v1'})
        self.store.update_secrets({'ai_key_host': 'example.test'})
        self.transport([httpx.Response(400, json={'error': {'code': 'chat_completions_disabled'}}),
                        self.response(), self.response()])
        await self.model.completion([], with_tools=False)
        await self.model.completion([], with_tools=False)
        self.assertEqual([r.url.path for r in self.requests],
                         ['/v1/chat/completions', '/v1/responses', '/v1/responses'])
        self.assertTrue(all('codex_cli_rs' not in r.headers['User-Agent'] for r in self.requests))

    async def test_other_chat_errors_do_not_trigger_an_extra_request(self):
        self.store.update_settings({'ai_base_url': 'https://example.test/v1'})
        self.store.update_secrets({'ai_key_host': 'example.test'})
        self.transport([httpx.Response(400, json={'error': {'code': 'bad_request'}})])
        with self.assertRaisesRegex(ValueError, '400'):
            await self.model.completion([])
        self.assertEqual(len(self.requests), 1)

    async def test_reasoning_limit_retries_before_executing_any_action(self):
        clipped = self.response('', status='incomplete',
                                incomplete_details={'reason': 'max_output_tokens'},
                                usage={'output_tokens_details': {'reasoning_tokens': 700}})
        self.transport([clipped, self.response('Вот ответ')])
        self.assertEqual((await self.model.completion([]))['content'], 'Вот ответ')
        self.assertEqual([json.loads(r.content)['max_output_tokens'] for r in self.requests],
                         [700, 8192])

    async def test_failed_response_with_a_tool_never_executes_it(self):
        self.transport([self.response(output=self.tool_output(), status='failed')])
        execute = AsyncMock()
        with self.assertRaisesRegex(ValueError, 'не завершил'):
            await self.model.run(10, execute)
        execute.assert_not_awaited()

    async def test_malformed_response_is_a_transient_failure(self):
        self.transport([httpx.Response(200, json={'object': 'response', 'output': None})])
        with self.assertRaises(ModelUnavailable):
            await self.model.completion([])

    async def test_cancelled_request_releases_capacity(self):
        started = asyncio.Event()
        async def handler(request):
            started.set()
            await asyncio.Event().wait()
        self.model.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        task = asyncio.create_task(self.model.completion([]))
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        await self.model.http.aclose()
        self.transport([self.response()])
        self.assertEqual((await self.model.completion([]))['content'], 'Привет, Оля!')


if __name__ == '__main__':
    unittest.main()
