import json
from pathlib import Path
import runpy
import sys
from unittest.mock import Mock

from google.oauth2 import id_token
import pytest
import requests

CLIENT = Path(__file__).resolve().parents[1] / 'scripts' / 'client.py'
ENDPOINT = 'https://hadoop.example.test'


def run_client(monkeypatch, request, *arguments):
    monkeypatch.setattr(sys, 'argv', [str(CLIENT), '--url', ENDPOINT, *arguments])
    credentials = Mock(return_value='fixture-token')
    monkeypatch.setattr(id_token, 'fetch_id_token', credentials)
    monkeypatch.setattr(requests, 'request', request)
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(CLIENT), run_name='__main__')
    credentials.assert_called_once()
    return stopped.value.code


def submit(monkeypatch, tmp_path, request):
    payload = {'profile': 'fixture', 'arguments': ['wordcount', 'data']}
    job = tmp_path / 'job.json'
    job.write_text(json.dumps(payload), encoding='utf-8')
    status = run_client(monkeypatch, request, 'submit', '--file', str(job), '--key', 'original-operation')
    request.assert_called_once()
    assert request.call_args.args == ('POST', ENDPOINT + '/jobs')
    assert request.call_args.kwargs['headers']['Idempotency-Key'] == 'original-operation'
    assert request.call_args.kwargs['json'] == payload
    return status


def test_submit_read_timeout_advises_same_key_and_payload_without_retry(monkeypatch, tmp_path, capsys):
    request = Mock(side_effect=requests.exceptions.ReadTimeout('raw transport detail'))
    assert submit(monkeypatch, tmp_path, request) == 1
    output = capsys.readouterr()
    assert output.out == ''
    assert 'Submission outcome unknown' in output.err
    assert 'same idempotency key' in output.err
    assert 'unchanged job file' in output.err
    assert 'raw transport detail' not in output.err
    assert 'Traceback' not in output.err


@pytest.mark.parametrize('http_status', [503, 504])
def test_submit_server_error_preserves_api_body_and_adds_replay_guidance(monkeypatch, tmp_path, capsys, http_status):
    body = '{"code":"SERVICE_UNAVAILABLE","request_id":"fixture"}'
    request = Mock(return_value=Mock(status_code=http_status, text=body))
    assert submit(monkeypatch, tmp_path, request) == 1
    output = capsys.readouterr()
    assert output.out == body + '\n'
    assert 'same idempotency key' in output.err
    assert 'unchanged job file' in output.err


@pytest.mark.parametrize('http_status,exit_status', [(202, 0), (200, 0), (409, 1)])
def test_submit_keeps_normal_success_conflict_and_replay_output(monkeypatch, tmp_path, capsys, http_status, exit_status):
    body = '{"status":"QUEUED"}'
    request = Mock(return_value=Mock(status_code=http_status, text=body))
    assert submit(monkeypatch, tmp_path, request) == exit_status
    assert capsys.readouterr() == (body + '\n', '')


def test_read_transport_failure_does_not_give_submission_instructions(monkeypatch, capsys):
    request = Mock(side_effect=requests.exceptions.ConnectionError('raw transport detail'))
    assert run_client(monkeypatch, request, 'get', 'fixture-job') == 1
    request.assert_called_once()
    assert request.call_args.args == ('GET', ENDPOINT + '/jobs/fixture-job')
    output = capsys.readouterr()
    assert output.out == ''
    assert 'No usable response' in output.err
    assert 'same idempotency key' not in output.err
    assert 'raw transport detail' not in output.err


def test_cancel_transport_error_advises_checking_recorded_state(monkeypatch, capsys):
    request = Mock(side_effect=requests.exceptions.ChunkedEncodingError('raw transport detail'))
    assert run_client(monkeypatch, request, 'cancel', 'fixture-job') == 1
    request.assert_called_once()
    assert request.call_args.args == ('POST', ENDPOINT + '/jobs/fixture-job/cancel')
    output = capsys.readouterr()
    assert output.out == ''
    assert 'Check the recorded job status' in output.err
    assert 'same idempotency key' not in output.err
