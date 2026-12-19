import pytest
from unittest.mock import patch, MagicMock
from scripts.create_viral_segments import (
    call_custom_api,
    verify_ai_connection,
    call_gemini,
)

def test_call_custom_api_success():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "choices": [
            {"message": {"content": "Hello world from custom LLM!"}}
        ]
    }

    with patch("requests.post", return_value=mock_resp) as mock_post:
        result = call_custom_api(
            prompt="Hi",
            base_url="http://localhost:11434/v1",
            api_key="sk-test-123",
            model_name="llama3.2"
        )
        assert result == "Hello world from custom LLM!"
        mock_post.assert_called_once()
        call_url = mock_post.call_args[0][0]
        assert call_url == "http://localhost:11434/v1/chat/completions"
        headers = mock_post.call_args[1].get("headers", {})
        assert headers.get("Authorization") == "Bearer sk-test-123"

def test_call_custom_api_no_api_key():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "choices": [
            {"message": {"content": "Local model output"}}
        ]
    }

    with patch("requests.post", return_value=mock_resp) as mock_post:
        result = call_custom_api(
            prompt="Hi",
            base_url="http://localhost:11434/v1/",
            api_key="",
            model_name="mistral"
        )
        assert result == "Local model output"
        headers = mock_post.call_args[1].get("headers", {})
        assert "Authorization" not in headers

def test_verify_ai_connection_custom_success():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "choices": [{"message": {"content": "ok"}}]
    }

    with patch("requests.post", return_value=mock_resp):
        ok, msg = verify_ai_connection(
            backend="custom",
            base_url="http://localhost:11434/v1",
            api_key="",
            model_name="llama3.2"
        )
        assert ok is True
        assert "Connected" in msg
        assert "llama3.2" in msg

def test_verify_ai_connection_custom_failure():
    mock_resp = MagicMock()
    mock_resp.status_code = 401
    mock_resp.text = "Invalid API key"

    with patch("requests.post", return_value=mock_resp):
        ok, msg = verify_ai_connection(
            backend="custom",
            base_url="https://api.openai.com/v1",
            api_key="bad-key",
            model_name="gpt-4o"
        )
        assert ok is False
        assert "401" in msg or "Invalid" in msg


def test_call_custom_api_max_tokens_default():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "choices": [
            {"message": {"content": '{"segments": []}'}}
        ]
    }

    with patch("requests.post", return_value=mock_resp) as mock_post:
        result = call_custom_api(
            prompt="Hello",
            base_url="http://localhost:11434/v1",
            api_key="sk-test",
            model_name="deepseek-v4.1",
        )
        assert result == '{"segments": []}'
        payload = mock_post.call_args[1].get("json", {})
        # Verify expanded token limit
        assert payload.get("max_tokens") == 131072


def test_clean_json_response_strips_unclosed_think_tags():
    from scripts.create_viral_segments import clean_json_response
    raw = "<think>\nThinking about viral segments...\n" + '{"segments": [{"title": "Seg 1"}]}'
    cleaned = clean_json_response(raw)
    assert len(cleaned.get("segments", [])) == 1
    assert cleaned["segments"][0]["title"] == "Seg 1"

def test_call_custom_api_truncation_warning(capsys):
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "choices": [
            {
                "finish_reason": "length",
                "message": {"content": None, "reasoning_content": "thinking..."},
            }
        ]
    }

    with patch("requests.post", return_value=mock_resp):
        call_custom_api(
            prompt="Hello",
            base_url="http://localhost:11434/v1",
            model_name="deepseek-r1",
        )
        captured = capsys.readouterr()
        assert "[WARN] Custom API response was truncated due to token limit (finish_reason=length)" in captured.out


def test_smart_clipping_fallback_passthrough(tmp_path):
    from scripts.smart_clipping import run_smart_clipping_pipeline

    with patch("scripts.create_viral_segments.load_transcript", return_value=[]), \
         patch("scripts.create_viral_segments.preprocess_transcript_for_ai", return_value="test"), \
         patch("scripts.create_viral_segments.call_gemini", return_value="invalid response without topics"), \
         patch("scripts.create_viral_segments.create") as mock_create:

        mock_create.return_value = {"segments": [{"id": 1}]}

        res = run_smart_clipping_pipeline(
            project_folder=str(tmp_path),
            ai_backend="gemini",
            chunk_size_arg=50000,
            prompt_file_arg="/tmp/test_prompt.txt",
        )

        assert res == {"segments": [{"id": 1}]}
        mock_create.assert_called_once()
        kwargs = mock_create.call_args[1]
        assert kwargs.get("chunk_size_arg") == 50000
        assert kwargs.get("prompt_file_arg") == "/tmp/test_prompt.txt"


def test_call_gemini_max_retries_one_fast_fail():
    mock_genai = MagicMock()
    mock_client = MagicMock()
    mock_genai.Client.return_value.__enter__.return_value = mock_client
    mock_err = Exception("429 Resource exhausted: Quota exceeded")
    setattr(mock_err, "status_code", 429)
    mock_client.models.generate_content.side_effect = mock_err

    with patch("scripts.create_viral_segments.HAS_GEMINI", True), \
         patch("scripts.create_viral_segments.genai", mock_genai), \
         patch("time.sleep") as mock_sleep:
        resp = call_gemini(
            prompt="Hello Gemini",
            api_key="fake-gemini-key",
            timeout=8.0,
            max_retries=1,
            max_tokens=1024,
            response_mime_type="application/json",
        )
        assert resp == "{}"
        mock_sleep.assert_not_called()
        mock_genai.Client.assert_called_once_with(
            api_key="fake-gemini-key",
            http_options={"timeout": 8000}
        )


def test_call_custom_api_structured_json():
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "choices": [
            {"message": {"content": '{"candidates": []}'}}
        ]
    }

    with patch("requests.post", return_value=mock_resp) as mock_post:
        resp = call_custom_api(
            prompt="Structured JSON prompt",
            base_url="http://localhost:11434/v1",
            response_mime_type="application/json",
            max_tokens=1024,
            timeout=8.0,
        )
        assert resp == '{"candidates": []}'
        mock_post.assert_called_once()
        payload = mock_post.call_args[1]["json"]
        assert payload.get("response_format") == {"type": "json_object"}
        assert payload.get("max_tokens") == 1024
        assert mock_post.call_args[1]["timeout"] == 8.0



def test_call_gemini_and_g4f_zero_or_negative_retries():
    from scripts.create_viral_segments import call_g4f
    with patch("scripts.create_viral_segments.HAS_GEMINI", True):
        assert call_gemini("prompt", api_key="fake", max_retries=0) == "{}"
        assert call_gemini("prompt", api_key="fake", max_retries=-1) == "{}"

    with patch("scripts.create_viral_segments.HAS_G4F", True):
        assert call_g4f("prompt", max_retries=0) == "{}"
        assert call_g4f("prompt", max_retries=-2) == "{}"


def test_call_custom_api_non_200_and_timeout_errors():
    import requests
    mock_resp = MagicMock()
    mock_resp.status_code = 502
    mock_resp.text = "<html><body>502 Bad Gateway</body></html>"

    with patch("requests.post", return_value=mock_resp):
        with pytest.raises(RuntimeError, match=r"Custom API failed \(502\)"):
            call_custom_api("prompt", base_url="http://localhost:11434/v1")

    with patch("requests.post", side_effect=requests.exceptions.Timeout("Read timed out")):
        with pytest.raises(requests.exceptions.Timeout):
            call_custom_api("prompt", base_url="http://localhost:11434/v1", timeout=8.0)


@pytest.mark.parametrize(
    "error_text,expected_limit",
    [
        ("Invalid max_tokens: must be <= 8192", 8192),
        ("Invalid parameter 'max_tokens': must be in range [1, 32768]", 32768),
        ("max_output_tokens exceeds maximum output tokens of 65536", 65536),
    ],
)
def test_call_custom_api_400_max_tokens_extracts_limit(error_text, expected_limit):
    mock_resp_400 = MagicMock()
    mock_resp_400.status_code = 400
    mock_resp_400.text = error_text

    mock_resp_200 = MagicMock()
    mock_resp_200.status_code = 200
    mock_resp_200.json.return_value = {
        "choices": [{"message": {"content": '{"segments": []}'}}]
    }

    with patch("requests.post", side_effect=[mock_resp_400, mock_resp_200]) as mock_post:
        result = call_custom_api(
            prompt="Hello",
            base_url="http://localhost:11434/v1",
            max_retries=1,
        )
        assert result == '{"segments": []}'
        assert mock_post.call_count == 2
        assert mock_post.call_args_list[0][1]["json"]["max_tokens"] == 131072
        assert mock_post.call_args_list[1][1]["json"]["max_tokens"] == expected_limit


def test_call_custom_api_400_max_tokens_step_down_fallback():
    def _resp_400():
        r = MagicMock()
        r.status_code = 400
        r.text = "Invalid max_tokens: 131072"
        return r

    mock_resp_200 = MagicMock()
    mock_resp_200.status_code = 200
    mock_resp_200.json.return_value = {
        "choices": [{"message": {"content": "ok"}}]
    }

    # 1-step success: 131072 -> 65536
    with patch("requests.post", side_effect=[_resp_400(), mock_resp_200]) as mock_post:
        assert call_custom_api("hi", base_url="http://localhost:11434/v1", max_retries=1) == "ok"
        assert mock_post.call_count == 2
        assert [c[1]["json"]["max_tokens"] for c in mock_post.call_args_list] == [131072, 65536]

    # 2-step success: 131072 -> 65536 -> 16384
    with patch("requests.post", side_effect=[_resp_400(), _resp_400(), mock_resp_200]) as mock_post:
        assert call_custom_api("hi", base_url="http://localhost:11434/v1", max_retries=1) == "ok"
        assert mock_post.call_count == 3
        assert [c[1]["json"]["max_tokens"] for c in mock_post.call_args_list] == [131072, 65536, 16384]

    # Terminal RuntimeError after 2 step-downs (3 total calls)
    with patch("requests.post", side_effect=[_resp_400(), _resp_400(), _resp_400()]) as mock_post:
        with pytest.raises(RuntimeError, match=r"Custom API failed \(400\)"):
            call_custom_api("hi", base_url="http://localhost:11434/v1", max_retries=1)
        assert mock_post.call_count == 3
        assert [c[1]["json"]["max_tokens"] for c in mock_post.call_args_list] == [131072, 65536, 16384]


def test_call_custom_api_400_response_format_and_max_tokens_combined():
    mock_resp_rf = MagicMock()
    mock_resp_rf.status_code = 400
    mock_resp_rf.text = "Invalid request: unsupported field 'response_format'"

    mock_resp_mt = MagicMock()
    mock_resp_mt.status_code = 400
    mock_resp_mt.text = "max_tokens must be less than or equal to 16384"

    mock_resp_200 = MagicMock()
    mock_resp_200.status_code = 200
    mock_resp_200.json.return_value = {
        "choices": [{"message": {"content": '{"ok": true}'}}]
    }

    with patch("requests.post", side_effect=[mock_resp_rf, mock_resp_mt, mock_resp_200]) as mock_post:
        result = call_custom_api(
            prompt="give json",
            base_url="http://localhost:11434/v1",
            response_mime_type="application/json",
            max_retries=1,
        )
        assert result == '{"ok": true}'
        assert mock_post.call_count == 3
        final_payload = mock_post.call_args_list[2][1]["json"]
        assert "response_format" not in final_payload
        assert final_payload["max_tokens"] == 16384


def test_call_custom_api_400_small_max_tokens_unparseable_not_retried():
    mock_resp_400 = MagicMock()
    mock_resp_400.status_code = 400
    mock_resp_400.text = "Invalid max_tokens"

    with patch("requests.post", return_value=mock_resp_400) as mock_post:
        with pytest.raises(RuntimeError, match=r"Custom API failed \(400\)"):
            call_custom_api(
                prompt="hi",
                base_url="http://localhost:11434/v1",
                max_tokens=1024,
                max_retries=1,
            )
        assert mock_post.call_count == 1


@pytest.mark.parametrize(
    "error_text,current_max,expected",
    [
        ("Invalid max_tokens: must be at most 65,536", 131072, 65536),
        ("Invalid parameter 'max_tokens': range [1, 32,768]", 131072, 32768),
        ("Prompt exceeds context length", 131072, None),
        ("Invalid max_tokens: 0", 131072, None),
        ("max_tokens must be <= 131072", 131072, None),
        ("max_tokens must be <= 262144", 131072, None),
    ],
)
def test_extract_max_tokens_limit_edge_cases(error_text, current_max, expected):
    from scripts.create_viral_segments import _extract_max_tokens_limit

    assert _extract_max_tokens_limit(error_text, current_max) == expected


@pytest.mark.parametrize(
    "error_text",
    [
        "Invalid max_tokens: 0",
        "max_tokens must be <= 262144",
    ],
)
def test_call_custom_api_400_max_tokens_invalid_parsed_limit_does_not_loop(error_text):
    def _resp_400():
        r = MagicMock()
        r.status_code = 400
        r.text = error_text
        return r

    with patch("requests.post", side_effect=[_resp_400(), _resp_400(), _resp_400()]) as mock_post:
        with pytest.raises(RuntimeError, match=r"Custom API failed \(400\)"):
            call_custom_api("hi", base_url="http://localhost:11434/v1", max_retries=1)
        assert mock_post.call_count == 3
        sent = [c[1]["json"]["max_tokens"] for c in mock_post.call_args_list]
        assert sent == [131072, 65536, 16384]


def test_call_custom_api_400_max_tokens_then_response_format_reverse_order():
    mock_resp_mt = MagicMock()
    mock_resp_mt.status_code = 400
    mock_resp_mt.text = "max_tokens cannot exceed 65,536"

    mock_resp_rf = MagicMock()
    mock_resp_rf.status_code = 400
    mock_resp_rf.text = "Invalid request: unsupported field 'response_format'"

    mock_resp_200 = MagicMock()
    mock_resp_200.status_code = 200
    mock_resp_200.json.return_value = {
        "choices": [{"message": {"content": '{"ok": true}'}}]
    }

    with patch("requests.post", side_effect=[mock_resp_mt, mock_resp_rf, mock_resp_200]) as mock_post:
        result = call_custom_api(
            prompt="give json",
            base_url="http://localhost:11434/v1",
            response_mime_type="application/json",
            max_retries=1,
        )
        assert result == '{"ok": true}'
        assert mock_post.call_count == 3
        p0 = mock_post.call_args_list[0][1]["json"]
        p1 = mock_post.call_args_list[1][1]["json"]
        p2 = mock_post.call_args_list[2][1]["json"]
        assert p0["max_tokens"] == 131072 and "response_format" in p0
        assert p1["max_tokens"] == 65536 and "response_format" in p1
        assert p2["max_tokens"] == 65536 and "response_format" not in p2


def test_call_custom_api_400_downgrade_preserved_across_429_retry():
    mock_resp_400 = MagicMock()
    mock_resp_400.status_code = 400
    mock_resp_400.text = "max_tokens must be at most 32,768"

    mock_resp_429 = MagicMock()
    mock_resp_429.status_code = 429
    mock_resp_429.text = "Rate limit exceeded"
    mock_resp_429.headers = {}

    mock_resp_200 = MagicMock()
    mock_resp_200.status_code = 200
    mock_resp_200.json.return_value = {
        "choices": [{"message": {"content": "ok"}}]
    }

    with patch("requests.post", side_effect=[mock_resp_400, mock_resp_429, mock_resp_200]) as mock_post, \
         patch("time.sleep") as mock_sleep:
        result = call_custom_api(
            prompt="hi",
            base_url="http://localhost:11434/v1",
            max_retries=2,
        )
        assert result == "ok"
        assert mock_post.call_count == 3
        mock_sleep.assert_called_once()
        sent = [c[1]["json"]["max_tokens"] for c in mock_post.call_args_list]
        assert sent == [131072, 32768, 32768]


@pytest.mark.parametrize("raw_max_tokens", [0, None])
def test_call_custom_api_falsy_max_tokens_defaults_to_131072(raw_max_tokens):
    mock_resp_200 = MagicMock()
    mock_resp_200.status_code = 200
    mock_resp_200.json.return_value = {
        "choices": [{"message": {"content": "ok"}}]
    }

    with patch("requests.post", return_value=mock_resp_200) as mock_post:
        assert call_custom_api(
            prompt="hi",
            base_url="http://localhost:11434/v1",
            max_tokens=raw_max_tokens,
        ) == "ok"
        assert mock_post.call_args[1]["json"]["max_tokens"] == 131072
