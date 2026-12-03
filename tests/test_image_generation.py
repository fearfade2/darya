import asyncio
import base64
import io
import json
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from PIL import Image

from app.dialogs import current_dialog
from app.image_generation import parse_generation_request
from tests import test_core as core
from tests import telegram_fixtures as tg


def png():
    output = io.BytesIO()
    Image.new('RGB', (32, 32), 'red').save(output, 'PNG')
    return output.getvalue()


def image_response():
    return httpx.Response(200, json={'data': [{'b64_json': base64.b64encode(png()).decode()}]})


class ImageGenerationTests(tg.TelegramFixture):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.store.update_settings({'ai_base_url':'https://api.example.com/v1','ai_model':'chat-model',
                                    'image_generation_model':'image-model','presence_enabled':False})
        self.store.update_secrets({'ai_key':'main-test-key','ai_key_host':'api.example.com'})
        self.requests = []
        async def handler(request):
            self.requests.append(request)
            return image_response()
        await self.mock_http(handler)
        self.client.upload_file = AsyncMock(return_value='uploaded-image')

    async def mock_http(self, handler):
        await self.rt.model.http.aclose()
        self.rt.model.http = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    def source(self, chat=10, sender=10, id=55):
        self.store.message(chat, 'user', 'Даша нарисуй кота', id, sender_id=sender)

    def fallback(self, id='backup', base='https://backup.example.com/v1', *, mode='images', enabled=True):
        row={'id':id,'name':'Резерв','enabled':enabled,'base_url':base,'model':'backup-image','api_mode':mode}
        self.store.update_settings({'image_generation_fallbacks':self.store.settings()['image_generation_fallbacks']+[row]})
        keys=self.store.secrets().get('image_generation_fallback_keys',{})
        keys[id]={'key':id+'-key','origin':['https',httpx.URL(base).host,443]}
        self.store.update_secrets({'image_generation_fallback_keys':keys})
        return row

    async def test_successful_primary_does_not_call_backups(self):
        self.fallback()
        await self.rt.image_generator.generate('кот')
        self.assertEqual(len(self.requests),1)

    async def test_same_endpoint_with_different_key_can_recover_from_expired_key(self):
        row=self.fallback(base='https://api.example.com/v1')
        row['model']='image-model'
        self.store.update_settings({'image_generation_fallbacks':[row]})
        async def handler(request):
            self.requests.append(request)
            return (httpx.Response(401) if request.headers['authorization']=='Bearer main-test-key'
                    else image_response())
        await self.mock_http(handler)
        await self.rt.image_generator.generate('кот')
        self.assertEqual([r.headers['authorization'] for r in self.requests],
                         ['Bearer main-test-key','Bearer backup-key'])

    async def test_identical_connection_is_not_retried_as_backup(self):
        row=self.fallback(base='https://api.example.com/v1')
        row['model']='image-model'
        self.store.update_settings({'image_generation_fallbacks':[row]})
        self.store.update_secrets({'image_generation_fallback_keys':{'backup':{
            'key':'main-test-key','origin':['https','api.example.com',443]}}})
        async def handler(request):
            self.requests.append(request)
            return httpx.Response(503)
        await self.mock_http(handler)
        with self.assertRaises(ValueError):
            await self.rt.image_generator.generate('кот')
        self.assertEqual(len(self.requests),1)

    async def test_slow_primary_is_cancelled_while_time_remains_for_backup(self):
        self.fallback()
        cancelled=asyncio.Event()
        async def handler(request):
            self.requests.append(request)
            if request.url.host=='api.example.com':
                try:
                    await asyncio.sleep(1)
                finally:
                    cancelled.set()
            return image_response()
        await self.mock_http(handler)
        with patch('app.image_generation.MAX_PROVIDER_SECONDS',0.03):
            image=await self.rt.image_generator.generate('кот')
        self.assertTrue(cancelled.is_set())
        self.assertEqual(Image.open(io.BytesIO(image)).format,'JPEG')
        self.assertEqual([r.url.host for r in self.requests],['api.example.com','backup.example.com'])

    async def test_http_errors_switch_to_backup_with_its_own_key(self):
        self.fallback()
        for code in (400,401,403,404,402,429,500,503):
            with self.subTest(code=code):
                requests=[]
                async def handler(request):
                    requests.append(request)
                    if request.url.host=='api.example.com':
                        self.assertEqual(request.headers['authorization'],'Bearer main-test-key')
                        return httpx.Response(code,json={'error':{'message':'main-test-key'}})
                    self.assertEqual(request.url.host,'backup.example.com')
                    self.assertEqual(request.headers['authorization'],'Bearer backup-key')
                    self.assertEqual(json.loads(request.content)['prompt'],'кот')
                    return image_response()
                await self.mock_http(handler)
                data=await self.rt.image_generator.generate('кот')
                self.assertEqual(Image.open(io.BytesIO(data)).format,'JPEG')
                self.assertEqual(len(requests),2)
                self.assertEqual(self.store.settings()['ai_model'],'chat-model')

    async def test_timeout_switches_once_and_delivers_only_one_image(self):
        self.fallback()
        async def handler(request):
            self.requests.append(request)
            if request.url.host=='api.example.com':raise httpx.ReadTimeout('main-test-key',request=request)
            return image_response()
        await self.mock_http(handler)
        self.source()
        self.rt.reply_states[10]={'media_sent':False}
        result=await self.rt.action(10,55,'generate_image',{'prompt':'кот'})
        self.assertTrue(result['sent'])
        self.client.send_file.assert_awaited_once()
        self.assertEqual(len(self.requests),2)
        with self.assertRaises(ValueError):await self.rt.action(10,55,'generate_image',{'prompt':'кот'})
        self.assertEqual(len(self.requests),2)

    async def test_bad_images_and_invalid_json_switch_to_backup(self):
        self.fallback()
        bad=[lambda:httpx.Response(200,content=b'<html>broken</html>'),
             lambda:httpx.Response(200,json={'data':[{'b64_json':'invalid!'}]}),
             lambda:httpx.Response(200,json={'data':[{'b64_json':base64.b64encode(b'not an image').decode()}]}),
             lambda:httpx.Response(200,json={'data':[{'url':'data:image/png;base64'}]}),
             lambda:httpx.Response(200,json={'data':[]})]
        for response in bad:
            requests=[]
            async def handler(request):
                requests.append(request)
                return response() if request.url.host=='api.example.com' else image_response()
            await self.mock_http(handler)
            await self.rt.image_generator.generate('кот')
            self.assertEqual(len(requests),2)

    async def test_backups_are_tried_in_order_once_each(self):
        self.fallback()
        self.fallback('second','https://second.example.com/v1')
        self.fallback('third','https://third.example.com/v1')
        async def handler(request):
            self.requests.append(request)
            return image_response() if request.url.host=='second.example.com' else httpx.Response(503)
        await self.mock_http(handler)
        await self.rt.image_generator.generate('кот')
        self.assertEqual([r.url.host for r in self.requests],['api.example.com','backup.example.com','second.example.com'])

    async def test_disabled_fallback_setting_keeps_single_attempt(self):
        self.fallback()
        self.store.update_settings({'image_generation_fallback_enabled':False})
        async def handler(request):
            self.requests.append(request);return httpx.Response(503)
        await self.mock_http(handler)
        with self.assertRaises(ValueError):await self.rt.image_generator.generate('кот')
        self.assertEqual(len(self.requests),1)

    async def test_disabled_backup_is_skipped(self):
        self.fallback(enabled=False)
        self.fallback('second','https://second.example.com/v1')
        async def handler(request):
            self.requests.append(request)
            return httpx.Response(503) if request.url.host=='api.example.com' else image_response()
        await self.mock_http(handler)
        await self.rt.image_generator.generate('кот')
        self.assertEqual([r.url.host for r in self.requests],['api.example.com','second.example.com'])

    async def test_all_failures_do_not_leak_keys_or_send(self):
        self.fallback()
        async def handler(request):
            self.requests.append(request)
            return httpx.Response(401,json={'error':{'message':'main-test-key backup-key'}})
        await self.mock_http(handler)
        with self.assertRaises(ValueError) as error:await self.rt.action(10,55,'generate_image',{'prompt':'кот'})
        self.assertNotIn('main-test-key',str(error.exception));self.assertNotIn('backup-key',str(error.exception))
        self.assertEqual(len(self.requests),2)
        self.client.send_file.assert_not_awaited()

    async def test_policy_refusal_does_not_switch_providers(self):
        self.fallback()
        async def handler(request):
            self.requests.append(request)
            return httpx.Response(400,json={'error':{'code':'content_policy_violation'}})
        await self.mock_http(handler)
        with self.assertRaisesRegex(ValueError,'отклонил сюжет'):await self.rt.image_generator.generate('кот')
        self.assertEqual(len(self.requests),1)

    async def test_guard_failure_after_primary_prevents_backup_and_delivery(self):
        self.fallback()
        async def handler(request):
            self.requests.append(request)
            self.store.update_settings({'enabled':False})
            return httpx.Response(503)
        await self.mock_http(handler)
        with self.assertRaises(ValueError):await self.rt.action(10,55,'generate_image',{'prompt':'кот'})
        self.assertEqual(len(self.requests),1)
        self.client.send_file.assert_not_awaited()

    async def test_changed_backup_key_stops_generation(self):
        self.fallback()
        async def handler(request):
            self.requests.append(request)
            self.store.update_secrets({'image_generation_fallback_keys':{}})
            return httpx.Response(503)
        await self.mock_http(handler)
        with self.assertRaisesRegex(ValueError,'Настройки генерации изменились'):
            await self.rt.action(10,55,'generate_image',{'prompt':'кот'})
        self.assertEqual(len(self.requests),1)
        self.client.send_file.assert_not_awaited()

    async def test_cancellation_does_not_start_backup(self):
        self.fallback()
        async def handler(request):
            self.requests.append(request);raise asyncio.CancelledError()
        await self.mock_http(handler)
        with self.assertRaises(asyncio.CancelledError):await self.rt.image_generator.generate('кот')
        self.assertEqual(len(self.requests),1)

    async def test_backup_key_is_not_sent_to_changed_origin(self):
        row=self.fallback()
        row['base_url']='https://other.example.com/v1'
        self.store.update_settings({'image_generation_fallbacks':[row]})
        async def handler(request):
            self.requests.append(request);return httpx.Response(503)
        await self.mock_http(handler)
        with self.assertRaises(ValueError):await self.rt.image_generator.generate('кот')
        self.assertEqual(len(self.requests),1)
        self.assertEqual(self.requests[0].url.host,'api.example.com')

    async def test_backup_can_use_chat_image_format(self):
        self.fallback(mode='chat')
        async def handler(request):
            self.requests.append(request)
            if request.url.host=='api.example.com':return httpx.Response(503)
            self.assertEqual(request.url.path,'/v1/chat/completions')
            self.assertEqual(json.loads(request.content)['modalities'],['image','text'])
            return httpx.Response(200,json={'choices':[{'message':{'images':[{'image_url':{
                'url':'data:image/png;base64,'+base64.b64encode(png()).decode()}}]}}]})
        await self.mock_http(handler)
        await self.rt.image_generator.generate('кот')
        self.assertEqual(len(self.requests),2)

    async def test_missing_primary_key_can_use_configured_backup(self):
        self.fallback()
        self.store.update_secrets({'ai_key':''})
        await self.rt.image_generator.generate('кот')
        self.assertEqual(len(self.requests),1)
        self.assertEqual(self.requests[0].url.host,'backup.example.com')
        self.assertTrue(self.rt.image_generator.last_provider['fallback'])

    async def test_explicit_probe_does_not_use_saved_backups(self):
        self.fallback()
        async def handler(request):
            self.requests.append(request);return httpx.Response(503)
        await self.mock_http(handler)
        with self.assertRaises(ValueError):await self.rt.image_generator.generate('кот',overrides={'model':'probe-model'})
        self.assertEqual(len(self.requests),1)

    async def test_separate_model_uses_images_api_and_leaves_chat_model_unchanged(self):
        data = await self.rt.image_generator.generate('кот')
        request = self.requests[0]
        self.assertEqual(request.url.path, '/v1/images/generations')
        self.assertEqual(json.loads(request.content), {'model':'image-model','prompt':'кот','n':1})
        self.assertEqual(request.headers['authorization'], 'Bearer main-test-key')
        self.assertEqual(Image.open(io.BytesIO(data)).format, 'JPEG')
        self.assertEqual(self.store.settings()['ai_model'], 'chat-model')

    async def test_separate_provider_needs_its_own_key(self):
        self.store.update_settings({'image_generation_base_url':'https://images.example.com/v1'})
        with self.assertRaisesRegex(ValueError, 'API-ключ'):
            await self.rt.image_generator.generate('кот')
        self.assertEqual(self.requests, [])

    async def test_separate_key_is_bound_to_provider_origin(self):
        self.store.update_settings({'image_generation_base_url':'https://images.example.com/v1'})
        self.store.update_secrets({'image_generation_key':'image-test-key',
                                  'image_generation_key_origin':['https','images.example.com',443]})
        await self.rt.image_generator.generate('кот')
        self.assertEqual(self.requests[0].headers['authorization'], 'Bearer image-test-key')
        self.store.update_settings({'image_generation_base_url':'https://other.example.com/v1'})
        with self.assertRaisesRegex(ValueError, 'API-ключ'):
            await self.rt.image_generator.generate('кот')
        self.assertEqual(len(self.requests), 1)

    async def test_chat_generation_reads_openrouter_image_result(self):
        async def handler(request):
            payload = json.loads(request.content)
            self.assertEqual(request.url.path, '/v1/chat/completions')
            self.assertEqual(payload['model'], 'image-model')
            self.assertEqual(payload['modalities'], ['image','text'])
            return httpx.Response(200,json={'choices':[{'message':{'images':[{'image_url':{
                'url':'data:image/png;base64,'+base64.b64encode(png()).decode()}}]}}]})
        await self.mock_http(handler)
        data = await self.rt.image_generator.generate('кот',overrides={'api_mode':'chat'})
        self.assertEqual(Image.open(io.BytesIO(data)).format, 'JPEG')

    async def test_public_image_download_does_not_receive_api_key(self):
        async def handler(request):
            if request.method == 'POST':
                return httpx.Response(200,json={'data':[{'url':'https://cdn.example.com/image.png?signature=test'}]})
            self.assertFalse(request.headers.get('authorization'))
            return httpx.Response(200,content=png())
        await self.mock_http(handler)
        with patch('app.image_generation.validate_public_url',new=AsyncMock()) as validate:
            await self.rt.image_generator.generate('кот')
        validate.assert_awaited_once_with('https://cdn.example.com/image.png?signature=test')

    async def test_api_errors_do_not_echo_keys_and_generation_is_not_retried(self):
        async def handler(request):
            self.requests.append(request)
            return httpx.Response(401,json={'error':{'message':'main-test-key'}})
        await self.mock_http(handler)
        with self.assertRaises(ValueError) as error:
            await self.rt.image_generator.generate('кот')
        self.assertNotIn('main-test-key',str(error.exception))
        self.assertEqual(len(self.requests),1)

    async def test_timeout_is_not_repeated_in_same_reply(self):
        async def handler(request):
            self.requests.append(request)
            raise httpx.ReadTimeout('timeout',request=request)
        await self.mock_http(handler)
        self.rt.reply_states[10]={'media_sent':False}
        for _ in range(2):
            with self.assertRaises(ValueError):
                await self.rt.action(10,55,'generate_image',{'prompt':'кот'})
        self.assertEqual(len(self.requests),1)
        self.client.send_file.assert_not_awaited()

    async def test_delivers_in_private_chat_and_removes_temporary_file(self):
        self.source()
        self.rt.reply_states[10]={'media_sent':False}
        result = await self.rt.action(10,55,'generate_image',{'prompt':'кот'})
        self.assertTrue(result['sent'])
        self.assertEqual(self.client.send_file.call_args.args[:2],(10,'uploaded-image'))
        self.assertEqual(self.client.send_file.call_args.kwargs['reply_to'],55)
        self.assertEqual(list((self.store.directory/'generated').iterdir()),[])
        self.assertTrue(self.rt.reply_states[10]['media_sent'])
        with self.assertRaises(ValueError):
            await self.rt.action(10,55,'generate_image',{'prompt':'ещё кот'})
        self.assertEqual(len(self.requests),1)

    async def test_delivers_to_group_request_without_global_permission(self):
        self.store.group_message(tg.GROUP,33,'Тема',sender_id=10,topic_id=33)
        self.store.group_message(tg.GROUP,55,'Даша нарисуй кота',sender_id=10,topic_id=33)
        self.source(tg.GROUP)
        token = current_dialog.set(self.store.dialog_scope(tg.GROUP,10))
        try:
            result = await self.rt.action(tg.GROUP,55,'generate_image',{'prompt':'кот'})
        finally:
            current_dialog.reset(token)
        self.assertTrue(result['sent'])
        self.assertEqual(self.client.send_file.call_args.args[0],tg.GROUP)
        self.assertEqual(self.client.send_file.call_args.kwargs['reply_to'],55)
        self.assertEqual(self.store.group_topic(tg.GROUP,55),33)
        self.assertEqual(self.store.rows('SELECT * FROM controller_permissions WHERE user_id=10'),[])

    async def test_disabled_during_generation_prevents_delivery(self):
        async def handler(request):
            self.store.update_settings({'enabled':False})
            return image_response()
        await self.mock_http(handler)
        with self.assertRaisesRegex(ValueError,'выключено'):
            await self.rt.action(10,55,'generate_image',{'prompt':'кот'})
        self.client.upload_file.assert_not_awaited()
        self.client.send_file.assert_not_awaited()

    async def test_dialog_archived_during_upload_prevents_delivery(self):
        token = current_dialog.set(self.store.dialog_scope(10))
        async def upload(*args):
            self.store.execute('INSERT INTO dialog_contexts(contact_id,sender_id,generation,started) VALUES (10,0,1,0)')
            return 'uploaded-image'
        self.client.upload_file.side_effect=upload
        try:
            with self.assertRaisesRegex(ValueError,'архив'):
                await self.rt.action(10,55,'generate_image',{'prompt':'кот'})
        finally:
            current_dialog.reset(token)
        self.client.send_file.assert_not_awaited()
        self.assertEqual(list((self.store.directory/'generated').iterdir()),[])

    async def test_private_direct_request_uses_generator_without_chat_planning(self):
        self.source(chat=tg.OWNER,sender=tg.OWNER)
        self.rt.model.run=AsyncMock()
        self.rt.control.plan=AsyncMock()
        await self.rt.reply(tg.OWNER,telegram_id=55,prepared=True)
        self.assertEqual(len(self.requests),1)
        self.client.send_file.assert_awaited_once()
        self.rt.model.run.assert_not_awaited()
        self.rt.telegram.send.assert_not_awaited()

    async def test_group_direct_request_uses_same_generation_path(self):
        self.source(chat=tg.GROUP,sender=10)
        self.rt.model.run=AsyncMock()
        await self.rt.reply(tg.GROUP,telegram_id=55,prepared=True)
        self.assertEqual(len(self.requests),1)
        self.assertEqual(self.client.send_file.call_args.args[0],tg.GROUP)
        self.rt.model.run.assert_not_awaited()

    async def test_missing_image_model_answers_instead_of_silence(self):
        self.store.update_settings({'image_generation_model':''})
        self.source()
        await self.rt.reply(10,telegram_id=55,prepared=True)
        self.assertEqual(len(self.requests),0)
        self.assertIn('ещё не указана',self.rt.telegram.send.call_args.args[1])


class ImageGenerationAPITests(unittest.IsolatedAsyncioTestCase):
    asyncSetUp=core.ApiTests.asyncSetUp
    asyncTearDown=core.ApiTests.asyncTearDown
    login=core.ApiTests.login
    mock_model_http=core.ApiTests.mock_model_http

    async def save_backup(self):
        response=await self.client.post('/api/ai/images/config',json={'model':'image-model','fallbacks':[{
            'name':'Мой резерв','base_url':'https://backup.example.com/v1','model':'backup-image','key':'private-backup-key'}]})
        self.assertEqual(response.status_code,200,response.text)
        return self.app.state.store.settings()['image_generation_fallbacks'][0]

    async def test_backup_configuration_never_returns_keys(self):
        await self.login()
        row=await self.save_backup()
        status=await self.client.get('/api/status')
        self.assertNotIn('private-backup-key',status.text)
        self.assertNotIn('key',row)
        self.assertEqual(status.json()['image_generation']['fallback_count'],1)
        db=self.app.state.store
        self.assertEqual(db.secrets()['image_generation_fallback_keys'][row['id']]['origin'],['https','backup.example.com',443])
        self.assertEqual(db.secret_path.stat().st_mode & 0o777,0o600)

    async def test_old_client_save_preserves_backup_connections(self):
        await self.login()
        row=await self.save_backup()
        db=self.app.state.store
        keys=db.secrets()['image_generation_fallback_keys']
        response=await self.client.post('/api/ai/images/config',json={'model':'changed-primary'})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(db.settings()['image_generation_fallbacks'],[row])
        self.assertEqual(db.secrets()['image_generation_fallback_keys'],keys)

    async def test_edit_without_key_preserves_origin_bound_backup_key(self):
        await self.login()
        row=await self.save_backup()
        response=await self.client.post('/api/ai/images/config',json={'model':'image-model','fallbacks':[row|{'model':'new-image'}]})
        self.assertEqual(response.status_code,200,response.text)
        db=self.app.state.store
        self.assertEqual(db.secrets()['image_generation_fallback_keys'][row['id']]['key'],'private-backup-key')

    async def test_changed_origin_removes_old_backup_key(self):
        await self.login()
        row=await self.save_backup()
        response=await self.client.post('/api/ai/images/config',json={'model':'image-model','fallbacks':[row|{'base_url':'https://other.example.com/v1'}]})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(self.app.state.store.secrets()['image_generation_fallback_keys'],{})
        self.assertEqual(response.json()['fallback_count'],0)

    async def test_removal_deletes_backup_secret_without_changing_main_key(self):
        await self.login()
        await self.save_backup()
        db=self.app.state.store
        db.update_secrets({'ai_key':'main-key'})
        response=await self.client.post('/api/ai/images/config',json={'model':'image-model','fallbacks':[]})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(db.settings()['image_generation_fallbacks'],[])
        self.assertEqual(db.secrets()['image_generation_fallback_keys'],{})
        self.assertEqual(db.secrets()['ai_key'],'main-key')

    async def test_bad_backup_does_not_partially_save_primary_or_secrets(self):
        await self.login()
        db=self.app.state.store
        before=db.settings(),db.secrets()
        for row in [{'base_url':'http://backup.example.com/v1','model':'image'},
                    {'base_url':'https://backup.example.com/v1','model':'image','key':'bad\nkey'},
                    {'id':'not-saved','base_url':'https://backup.example.com/v1','model':'image'},
                    {'base_url':'https://backup.example.com/v1','model':'image','key':'secret','clear_key':True}]:
            response=await self.client.post('/api/ai/images/config',json={'model':'new-primary','key':'new-main-key','fallbacks':[row]})
            self.assertEqual(response.status_code,400,response.text)
            self.assertEqual((db.settings(),db.secrets()),before)

    async def test_backup_probe_uses_saved_key_without_saving_or_sending(self):
        await self.login()
        row=await self.save_backup()
        db=self.app.state.store
        before=db.settings(),db.secrets()
        requests=[]
        def handler(request):
            requests.append(request)
            self.assertEqual(request.url.host,'backup.example.com')
            self.assertEqual(request.headers['authorization'],'Bearer private-backup-key')
            self.assertEqual(json.loads(request.content)['model'],'backup-image')
            return image_response()
        await self.mock_model_http(handler)
        response=await self.client.post('/api/ai/images/test',json={'fallback_id':row['id']})
        self.assertEqual(response.status_code,200,response.text)
        result=await self.preview_result(response.json()['run_id'])
        self.assertEqual(result.json()['status'],'complete')
        self.assertEqual(len(requests),1)
        self.assertEqual((db.settings(),db.secrets()),before)
        self.assertEqual(db.rows("SELECT * FROM messages WHERE role='assistant'"),[])

    async def test_backup_probe_cannot_reuse_key_at_other_origin(self):
        await self.login()
        row=await self.save_backup()
        requests=[]
        await self.mock_model_http(lambda request:requests.append(request) or image_response())
        response=await self.client.post('/api/ai/images/test',json={'fallback_id':row['id'],'base_url':'https://other.example.com/v1'})
        self.assertEqual(response.status_code,400,response.text)
        self.assertEqual(requests,[])

    async def preview_result(self, run_id):
        for _ in range(200):
            response=await self.client.get('/api/ai/images/test/'+run_id)
            if response.json().get('status')!='running':return response
            await asyncio.sleep(0.01)
        self.fail('Preview did not finish')

    async def test_configuration_is_separate_and_key_never_returns_to_browser(self):
        await self.login()
        db = self.app.state.store
        previous = (db.settings()['ai_model'],db.settings()['ai_base_url'])
        response = await self.client.post('/api/ai/images/config',json={
            'model':'image-model','base_url':'https://images.example.com/v1','key':'private-image-key'})
        self.assertEqual(response.status_code,200,response.text)
        status = await self.client.get('/api/status')
        self.assertNotIn('private-image-key',status.text)
        self.assertTrue(status.json()['image_generation']['configured'])
        self.assertEqual((db.settings()['ai_model'],db.settings()['ai_base_url']),previous)
        self.assertEqual(db.secret_path.stat().st_mode & 0o777,0o600)

    async def test_image_configuration_requires_auth_and_rejects_wrong_origin(self):
        body={'model':'image-model'}
        self.assertEqual((await self.client.post('/api/ai/images/config',json=body)).status_code,401)
        await self.login()
        response=await self.client.post('/api/ai/images/config',json=body,headers={'Origin':'https://other.example'})
        self.assertEqual(response.status_code,403)

    async def test_invalid_url_or_key_does_not_modify_configuration(self):
        await self.login()
        db=self.app.state.store
        before=db.settings(),db.secrets()
        for body in [{'model':'test','base_url':'http://images.example.com/v1'},
                     {'model':'test','key':'invalid\nkey'}]:
            response=await self.client.post('/api/ai/images/config',json=body)
            self.assertEqual(response.status_code,400,response.text)
            self.assertEqual((db.settings(),db.secrets()),before)

    async def test_probe_generates_preview_without_saving_or_sending(self):
        await self.login()
        before=self.app.state.store.settings(),self.app.state.store.secrets()
        await self.mock_model_http(lambda request:image_response())
        response=await self.client.post('/api/ai/images/test',json={
            'base_url':'https://images.example.com/v1','model':'unsaved-image-model','key':'unsaved-key'})
        self.assertEqual(response.status_code,200,response.text)
        run_id=response.json()['run_id']
        result=await self.preview_result(run_id)
        self.assertEqual(result.json()['status'],'complete')
        self.assertTrue(result.json()['image'].startswith('data:image/jpeg;base64,'))
        self.assertEqual((self.app.state.store.settings(),self.app.state.store.secrets()),before)
        self.assertEqual(self.app.state.store.rows("SELECT * FROM messages WHERE role='assistant'"),[])

    async def test_model_discovery_marks_image_models_without_selecting_chat_model(self):
        await self.login()
        await self.mock_model_http(lambda request:httpx.Response(200,json={'data':[
            {'id':'chat-model'}, {'id':'flux-pro'},
            {'id':'custom-image','architecture':{'output_modalities':['image']}}]}))
        response=await self.client.post('/api/ai/images/models',json={
            'base_url':'https://images.example.com/v1','key':'test'})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()['image_models'],['custom-image','flux-pro'])
        self.assertEqual(self.app.state.store.settings()['image_generation_model'],'')

    async def test_clear_separate_key_does_not_clear_main_key(self):
        await self.login()
        db=self.app.state.store
        db.update_secrets({'ai_key':'main-key','image_generation_key':'separate-key'})
        response=await self.client.post('/api/ai/images/config',json={'model':'image-model','clear_key':True})
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(db.secrets()['ai_key'],'main-key')
        self.assertEqual(db.secrets()['image_generation_key'],'')

    async def test_preview_is_bound_to_the_session_that_requested_it(self):
        await self.login()
        await self.mock_model_http(lambda request:image_response())
        response=await self.client.post('/api/ai/images/test',json={'model':'image-model','key':'test'})
        run_id=response.json()['run_id']
        await self.preview_result(run_id)
        await self.client.post('/api/logout')
        await self.login()
        result=await self.client.get('/api/ai/images/test/'+run_id)
        self.assertEqual(result.status_code,403)


class ImageRequestParsingTests(unittest.TestCase):
    def test_drawing_requests_keep_the_requested_subject(self):
        for text in ['Даша нарисуй кота','можешь нарисовать кота','сгенерируй кота','создай изображение кота']:
            self.assertEqual(parse_generation_request(text),'кота')

    def test_discussion_negation_and_quotes_do_not_trigger_direct_generation(self):
        for text in ['Ты умеешь рисовать?','не рисуй кота','Он сказал: нарисуй кота','найди фото кота']:
            self.assertIsNone(parse_generation_request(text))
