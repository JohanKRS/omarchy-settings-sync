"""Bidirectional Claude protocol fixture; never contacts a model."""
import json
import sys


def send(message):
    print(json.dumps(message), flush=True)


for line in sys.stdin:
    message = json.loads(line)
    if message["type"] == "control_request":
        request = message["request"]
        result = {}
        if request["subtype"] == "initialize":
            result = {"models": [{"value": "opus", "displayName": "Opus",
                                   "supportedEffortLevels": ["low", "high"]}]}
        elif request['subtype'] == 'rename_session':
            result = {'received': request}
        send({"type": "control_response", "response": {"subtype": "success",
              "request_id": message["request_id"], "response": result}})
        if request["subtype"] == "interrupt":
            send({"type": "control_cancel_request", "request_id": "question"})
            send({"type": "result", "is_error": True, "result": "Interrupted"})
    elif message["type"] == "user":
        send({"type": "system", "subtype": "init", "session_id": message["session_id"]})
        text = message['message']['content']
        if 'REPORT-USAGE' in text:
            send({'type': 'system', 'subtype': 'compact_boundary', 'compact_metadata': {'trigger': 'auto'}})
            send({'type': 'assistant', 'message': {'id': 'measured', 'content': [{'type': 'text', 'text': 'Measured'}]}})
            send({'type': 'result', 'subtype': 'success', 'is_error': False, 'usage': {
                'input_tokens': 120, 'cache_creation_input_tokens': 880, 'cache_read_input_tokens': 9000,
                'output_tokens': 345}})
            continue
        if 'CONTINUE-IN-CLAUDE' in text:
            send({'type': 'assistant', 'message': {'id': 'continued', 'content': [{'type': 'text', 'text': 'Claude continued'}]}})
            send({'type': 'result', 'subtype': 'success', 'is_error': False})
            continue
        if 'Show inline alternatives' in text or 'Which color?\nBlue' in text:
            choosing = 'Show inline alternatives' in text
            send({'type': 'assistant', 'message': {'id': 'inline-question' if choosing else 'inline-answer',
                  'content': [{'type': 'text', 'text': 'Which color?\n\n1. Blue\n2. Green' if choosing else 'Received inline answer'}]}})
            if not choosing:
                send({'type': 'result', 'subtype': 'success', 'is_error': False})
            continue
        send({"type": "control_request", "request_id": "question", "request": {
            "subtype": "can_use_tool", "tool_name": "AskUserQuestion", "input": {"questions": [
                {"question": "Which color?", "header": "Color", "options": [{"label": "Blue"}, {"label": "Green"}]},
                {"question": "Which extras?", "header": "Extras", "multiSelect": True,
                 "options": [{"label": "One"}, {"label": "Two"}]},
            ]}}})
    elif message["type"] == "control_response":
        response = message["response"]
        send({"type": "stream_event", "event": {"type": "message_start", "message": {"id": "reply"}}})
        send({"type": "stream_event", "event": {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Received"}}})
        send({"type": "assistant", "message": {"id": "reply", "content": [{"type": "text", "text": json.dumps(response.get("response", {}))}]}})
        send({"type": "result", "subtype": "success", "is_error": False})
