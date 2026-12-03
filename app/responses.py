"""Translate the application's chat messages to the Responses wire format."""

from urllib.parse import urlsplit


def client_headers(base_url):
    if urlsplit(base_url).hostname == 'api.xingchiapi.com':
        return {'User-Agent': 'codex_cli_rs/0.166.0'}
    return {}


def responses_only(base_url):
    return urlsplit(base_url).hostname == 'api.xingchiapi.com'


def input_content(content):
    if isinstance(content, str):
        return content
    result = []
    for part in content or []:
        if part['type'] == 'text':
            result.append({'type': 'input_text', 'text': part['text']})
        elif part['type'] == 'image_url':
            image = part['image_url']
            result.append({'type': 'input_image', 'image_url': image['url']})
            if image.get('detail'):
                result[-1]['detail'] = image['detail']
        else:
            raise ValueError('Неподдерживаемый тип содержимого для Responses API')
    return result


def input_mentions_json(inputs):
    for item in inputs:
        content = item.get('content', '')
        if isinstance(content, list):
            content = '\n'.join(part.get('text', '') for part in content
                                if part.get('type') == 'input_text')
        if isinstance(content, str) and 'json' in content.lower():
            return True
    return False


def request_payload(chat, *, base_url=''):
    inputs, instructions = [], []
    for message in chat['messages']:
        role = message['role']
        if role in {'system', 'developer'}:
            content = input_content(message.get('content'))
            instructions.append(content if isinstance(content, str) else '\n'.join(
                part['text'] for part in content if part['type'] == 'input_text'))
        elif role == 'tool':
            inputs.append({'type': 'function_call_output', 'call_id': message['tool_call_id'],
                           'output': message['content']})
        elif role == 'assistant' and message.get('_responses_output'):
            inputs.extend(message['_responses_output'])
        else:
            if message.get('content') is not None:
                inputs.append({'role': role, 'content': input_content(message['content'])})
            for call in message.get('tool_calls') or []:
                inputs.append({'type': 'function_call', 'call_id': call['id'],
                               'name': call['function']['name'], 'arguments': call['function']['arguments']})
    result = {'model': chat['model'], 'input': inputs, 'store': False,
              'max_output_tokens': chat['max_tokens'],
              'include': ['reasoning.encrypted_content']}
    if instructions:
        result['instructions'] = '\n\n'.join(instructions)
    if 'temperature' in chat:
        result['temperature'] = chat['temperature']
    if 'tools' in chat:
        result['tools'] = [tool['function'] | {'type': 'function', 'strict': False}
                           for tool in chat['tools']]
        result['tool_choice'] = chat.get('tool_choice', 'auto')
    if chat.get('response_format'):
        if responses_only(base_url) and chat['response_format'].get('type') == 'json_object':
            # This gateway rejects JSON mode upstream. Callers still validate
            # the JSON before using it to select or execute an action.
            result['instructions'] = result.get('instructions', '') + (
                '\n\nВерни только один корректный JSON-объект, без Markdown и текста снаружи.')
        else:
            result['text'] = {'format': chat['response_format']}
            if chat['response_format'].get('type') == 'json_object' and not input_mentions_json(inputs):
                # The JSON-mode guard checks input messages, excluding the
                # separate instructions field used for system messages.
                inputs.insert(0, {'role': 'developer', 'content': 'Return a valid JSON object.'})
    return result


def chat_response(body):
    if body.get('object') != 'response' or not isinstance(body.get('output'), list):
        raise ValueError('Не получен объект Responses API')
    texts, calls = [], []
    for item in body['output']:
        if item['type'] == 'message':
            for part in item.get('content', []):
                if part['type'] == 'output_text':
                    texts.append(part['text'])
                elif part['type'] == 'refusal':
                    texts.append(part['refusal'])
        elif item['type'] == 'function_call':
            calls.append({'id': item['call_id'], 'type': 'function',
                          'function': {'name': item['name'], 'arguments': item['arguments']}})
    message = {'role': 'assistant', 'content': '\n'.join(texts) or None}
    if calls:
        message['tool_calls'] = calls
        message['_responses_output'] = body['output']
    status = body.get('status')
    finish = 'tool_calls' if calls else 'stop'
    if status == 'incomplete':
        finish = 'length' if (body.get('incomplete_details') or {}).get('reason') == 'max_output_tokens' else 'error'
    elif status in {'failed', 'cancelled', 'queued', 'in_progress'}:
        finish = 'cancelled' if status == 'cancelled' else 'error'
    usage = body.get('usage') or {}
    return {'choices': [{'message': message, 'finish_reason': finish}],
            'usage': {'completion_tokens_details': usage.get('output_tokens_details') or {}}}
