import json
import os
import re
import sys
import time
import ast
import io
import concurrent.futures
import threading
import random
from typing import Any, Optional, Dict, List, Tuple
from unittest.mock import Mock, MagicMock

try:
    import requests
    from requests.adapters import HTTPAdapter
except ImportError:
    requests = None
    HTTPAdapter = None

# Configura stdout para evitar erros de encoding no Windows (substitui caracteres inválidos por ?)
if sys.platform == "win32" and sys.stdout and hasattr(sys.stdout, 'buffer') and "pytest" not in sys.modules:
    try:
        sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding=sys.stdout.encoding or 'utf-8', errors='replace', line_buffering=True)
    except Exception:
        pass

# Tenta importar bibliotecas de IA opcionalmente
try:
    from google import genai
    HAS_GEMINI = True
except ImportError:
    genai = None
    HAS_GEMINI = False

try:
    import g4f
    HAS_G4F = True
except ImportError:
    HAS_G4F = False

try:
    from llama_cpp import Llama
    HAS_LLAMA_CPP = True
except ImportError:
    HAS_LLAMA_CPP = False
try:
    from scripts import virality_rubric
except ImportError:
    try:
        import virality_rubric
    except ImportError:
        virality_rubric = None

# --- Strategy 6: Client & HTTP Connection Pooling ---
_HTTP_SESSION = None
_HTTP_LOCK = threading.Lock()

def get_http_session():
    """
    Returns a thread-safe singleton requests.Session with connection pooling mounted.
    """
    global _HTTP_SESSION
    if _HTTP_SESSION is None:
        with _HTTP_LOCK:
            if _HTTP_SESSION is None:
                if requests is None:
                    raise ImportError("The 'requests' package is not installed.")
                session = requests.Session()
                if HTTPAdapter is not None:
                    adapter = HTTPAdapter(pool_connections=10, pool_maxsize=20, max_retries=0)
                    session.mount("http://", adapter)
                    session.mount("https://", adapter)
                _HTTP_SESSION = session
    return _HTTP_SESSION

_GENAI_CLIENTS: Dict[Tuple[str, Optional[float]], Any] = {}
_GENAI_LOCK = threading.Lock()

def get_gemini_client(api_key: str, timeout=None):
    """
    Returns a thread-safe cached genai.Client instance per (api_key, timeout).
    Bypasses caching when genai.Client is mocked to preserve unit test isolation.
    """
    global _GENAI_CLIENTS
    if not HAS_GEMINI or genai is None:
        raise ImportError(
            "The 'google-genai' package is not installed. "
            "Install it with: pip install google-genai"
        )
    client_cls = getattr(genai, "Client", None)
    client_kwargs = {"api_key": str(api_key or "").strip()}
    if timeout is not None:
        client_kwargs["http_options"] = {"timeout": int(float(timeout) * 1000)}

    if isinstance(client_cls, (Mock, MagicMock)):
        return genai.Client(**client_kwargs)

    api_key_str = str(api_key or "").strip()
    cache_key = (api_key_str, timeout)
    with _GENAI_LOCK:
        if cache_key not in _GENAI_CLIENTS:
            _GENAI_CLIENTS[cache_key] = genai.Client(**client_kwargs)
        return _GENAI_CLIENTS[cache_key]

def _reset_gemini_clients():
    """
    Resets cached Gemini clients and closes HTTP session pool (useful for tests).
    """
    global _GENAI_CLIENTS, _HTTP_SESSION
    with _GENAI_LOCK:
        _GENAI_CLIENTS.clear()
    with _HTTP_LOCK:
        if _HTTP_SESSION is not None:
            try:
                _HTTP_SESSION.close()
            except Exception:
                pass
            _HTTP_SESSION = None

def call_local_llm(prompt, model_name=None):
    """Fallback stub for local LLM invocation."""
    if not HAS_LLAMA_CPP:
        print("[WARN] llama-cpp-python not installed.")
        return "{}"
    return "{}"

def build_hook_title_prompt(transcript_chunk: str, language_instruction: str = "Same Language as Transcript") -> str:
    """
    Builds a focused prompt for LLM to generate a high-converting, curiosity-inducing
    Stop-the-Scroll hook title using 4 proven copywriting frameworks.
    """
    return f"""You are an elite short-form video strategist and copywriter.
Analyze the transcript below and generate a high-converting "Stop-the-Scroll" hook headline.

CALIBRATED HOOK FRAMEWORKS (Pick the one that fits best):
1. Negative Warning / FOMO: Highlight a costly mistake, trap, or urgent warning (e.g. 'JANGAN PERNAH LAKUKAN INI!', 'KESALAHAN FATAL BISNIS!').
2. Curiosity Gap / Counter-Intuitive: Create unbearable curiosity about an unexpected truth (e.g. 'KENAPA CARA INI SALAH?!', 'RAHASIA GELAP ALGORITMA!').
3. Speed / High-Value Outcome: Promise a specific, shocking result (e.g. 'DAPAT 100 JUTA DALAM 30 HARI?!', 'TRIK CEPAT TEMBUS FYP!').
4. Direct Challenge / Accusation: Call out the viewer directly (e.g. 'KAMU MASIH SALAH PAHAM?!', 'STOP BIKIN KONTEN BEGINI!').

STRICT ANTI-FLUFF RULES:
- Length: strictly 3 to 6 words.
- ALL CAPS ONLY.
- BANNED: Never start with passive fluff like 'Tips untuk...', 'Cara membuat...', 'Membahas tentang...', 'Apakah kamu tahu...'.
- Language: Output in the {language_instruction}.
- Return JSON ONLY with key "hook_title".

TRANSCRIPT:
{transcript_chunk}

OUTPUT JSON ONLY:
{{"hook_title": "YOUR HOOK HEADLINE HERE"}}"""


def extract_hook_title_from_response(response_text: str, fallback: str = "VIRAL HOOK") -> str:
    """
    Extracts and normalizes a hook title from LLM JSON response or raw string.
    """
    if not response_text:
        return fallback.strip().upper()

    title = ""
    # Try json parse
    try:
        data = clean_json_response(response_text)
        if isinstance(data, dict):
            if data.get("hook_title"):
                title = str(data["hook_title"]).strip().upper()
            elif data.get("title"):
                title = str(data["title"]).strip().upper()
            else:
                segments = data.get("segments", [])
                if segments and isinstance(segments[0], dict):
                    cand = segments[0].get("hook_title") or segments[0].get("title")
                    if cand:
                        title = str(cand).strip().upper()
    except Exception:
        pass

    # Direct json loads attempt
    if not title:
        try:
            data = json.loads(response_text)
            if isinstance(data, dict):
                cand = data.get("hook_title") or data.get("title")
                if cand:
                    title = str(cand).strip().upper()
        except Exception:
            pass

    # Regex search for "hook_title": "..."
    if not title:
        match = re.search(r'["\']hook_title["\']\s*:\s*["\']([^"\']+)["\']', response_text, re.IGNORECASE)
        if match:
            title = match.group(1).strip().upper()

    # Plain text cleanup if response is just a line of text
    if not title:
        lines = [line.strip().strip('"\'`') for line in response_text.splitlines() if line.strip()]
        if lines:
            first_line = lines[0]
            if not first_line.startswith(("{", "[", "```")):
                title = first_line.strip().upper()

    if not title:
        title = fallback.strip().upper()

    # Sanitize passive fluff prefixes
    FLUFF_PREFIXES = [
        "TIPS UNTUK ", "TIPS ", "CARA CEPAT UNTUK ", "MEMBAHAS TENTANG ",
        "APAKAH ANDA TAHU ", "BAGAIMANA CARA ", "INILAH CARA "
    ]
    changed = True
    while changed:
        changed = False
        for prefix in FLUFF_PREFIXES:
            if title.startswith(prefix):
                title = title[len(prefix):].strip()
                changed = True
                break

    if not title:
        title = fallback.strip().upper()

    # Limit to 6 words max
    words = title.split()
    if len(words) > 6:
        title = " ".join(words[:6])

    return title

def clean_json_response(response_text):
    """
    Limpa a resposta focando em encontrar o objeto JSON que contém a chave "segments".
    Estratégia: 
    1. Busca a palavra "segments", encontra o '{' anterior e usa raw_decode.
    2. Fallback: Parsear lista de segmentos item a item (recuperação de JSON truncado).
    """
    if not isinstance(response_text, str):
        response_text = str(response_text)
    
    if not response_text:
        return {"segments": []}

    # 1. Limpeza preliminar
    # Strip complete think blocks
    response_text = re.sub(r'<think>.*?</think>', '', response_text, flags=re.DOTALL)
    # Strip unclosed think block at start if present
    response_text = re.sub(r'^\s*<think>.*?(?=\{)', '', response_text, flags=re.DOTALL)
    # Normaliza escapes excessivos (\n virando \\n) e aspas se parecer necessário
    try:
        if "\\n" in response_text or "\\\"" in response_text:
             # Tenta um decode básico de escapes
             response_text = response_text.replace("\\n", "\n").replace("\\\"", "\"").replace("\\'", "'")
    except:
        pass

    # 2. Busca pela palavra-chave "segments"
    # Procura índices de todas as ocorrências de 'segments'
    matches = [m.start() for m in re.finditer(r'segments', response_text)]
    
    if not matches:
        # Se não achou segments, retorna vazio
        return {"segments": []}

    # Tenta extrair JSON válido a partir de cada ocorrência
    for match_idx in matches:
        # Procura o '{' mais próximo ANTES de "segments"
        # Limita busca a 5000 chars para trás para performance
        start_search = max(0, match_idx - 5000)
        snippet_before = response_text[start_search:match_idx]
        
        # Encontra o ÚLTIMO '{' no snippet
        last_open_rel = snippet_before.rfind('{')
        
        if last_open_rel != -1:
            real_start = start_search + last_open_rel
            candidate_text = response_text[real_start:]
            
            # Tentativa A: json.raw_decode
            try:
                decoder = json.JSONDecoder()
                obj, _ = decoder.raw_decode(candidate_text)
                if 'segments' in obj and isinstance(obj['segments'], list):
                    return obj
            except:
                pass
            
            # Tentativa B: ast.literal_eval
            try:
                balance = 0
                in_string = False
                escape = False
                found_end = -1
                
                for i, char in enumerate(candidate_text):
                    if escape:
                        escape = False
                        continue
                    if char == '\\':
                        escape = True
                        continue
                    if char == "'" or char == '"':
                        in_string = not in_string
                        continue
                        
                    if not in_string:
                        if char == '{':
                            balance += 1
                        elif char == '}':
                            balance -= 1
                            if balance == 0:
                                found_end = i
                                break
                
                if found_end != -1:
                    clean_cand = candidate_text[:found_end+1]
                    obj = ast.literal_eval(clean_cand)
                    if 'segments' in obj and isinstance(obj['segments'], list):
                        return obj
            except:
                pass

    # 3. Fallback: Extração bruta de markdown
    try:
        match = re.search(r"```json(.*?)```", response_text, re.DOTALL)
        if match:
            return json.loads(match.group(1))
    except:
        pass
        
    # 4. LAST RESORT: Fragment Parser (Para JSON truncado/incompleto)
    # Procura por "segments": [ e tenta parsear item por item
    try:
        match_list = re.search(r'"segments"\s*:\s*\[', response_text)
        if match_list:
            start_pos = match_list.end()
            current_pos = start_pos
            found_segments = []
            decoder = json.JSONDecoder()
            
            while True:
                while current_pos < len(response_text) and response_text[current_pos] in ' \t\n\r,':
                    current_pos += 1
                
                if current_pos >= len(response_text):
                    break
                    
                if response_text[current_pos] == ']':
                    break
                
                try:
                    obj, end_pos = decoder.raw_decode(response_text[current_pos:])
                    if isinstance(obj, dict):
                        found_segments.append(obj)
                    current_pos += end_pos
                except json.JSONDecodeError:
                    break
                    
            if found_segments:
                print(f"[INFO] Recuperado {len(found_segments)} segmentos de JSON truncado.")
                return {"segments": found_segments}
    except:
        pass

    return {"segments": []}


def preprocess_transcript_for_ai(segments, tag_interval: float = 12.0):
    """
    Concatenates transcript segments into a single string with embedded time tags.
    Emits (XXs) tags every tag_interval seconds (default 12.0s) for token efficiency.
    """
    if not segments:
        return ""

    full_text = ""
    last_tag_time = -100  # Force first tag
    
    # Try to start with (0s) based on first segment
    first_start = segments[0].get('start', 0)
    full_text += f"({int(first_start)}s) "
    last_tag_time = first_start

    for seg in segments:
        text = seg.get('text', '').strip()
        end_time = seg.get('end', 0)
        
        full_text += text + " "
        
        if end_time - last_tag_time >= tag_interval:
            full_text += f"({int(end_time)}s) "
            last_tag_time = end_time

    return full_text.strip()

def call_gemini(
    prompt,
    api_key,
    model_name="gemini-2.5-flash-lite-preview-09-2025",
    timeout=None,
    max_tokens=None,
    max_retries=5,
    base_wait=2.0,
    response_mime_type=None,
):
    if not HAS_GEMINI:
        raise ImportError(
            "The 'google-genai' package is not installed. "
            "Install it with: pip install google-genai"
        )

    api_key = str(api_key or "").strip()
    model_name = str(model_name or "").strip()
    prompt = str(prompt or "").strip()

    if not api_key:
        raise ValueError(
            "Gemini API key is empty."
        )

    if not model_name:
        raise ValueError(
            "Gemini model name is empty."
        )

    if not prompt:
        raise ValueError(
            "Gemini prompt is empty."
        )

    max_retries = 5 if max_retries is None else int(max_retries)
    base_wait = 2.0 if base_wait is None else float(base_wait)

    if max_retries < 1:
        return "{}"

    retryable_status_codes = {
        429,
        500,
        502,
        503,
        504,
    }

    retryable_messages = (
        "429",
        "resource_exhausted",
        "quota exceeded",
        "rate limit",
        "too many requests",
        "500",
        "502",
        "503",
        "504",
        "internal server error",
        "service unavailable",
        "deadline exceeded",
        "temporarily unavailable",
    )

    client_kwargs = {"api_key": api_key}
    if timeout is not None:
        client_kwargs["http_options"] = {"timeout": int(float(timeout) * 1000)}

    config = None
    config_kwargs = {}
    if max_tokens is not None:
        config_kwargs["max_output_tokens"] = int(max_tokens)
    if response_mime_type is not None:
        config_kwargs["response_mime_type"] = str(response_mime_type)

    if config_kwargs:
        genai_types = getattr(genai, "types", None)
        if genai_types is not None and hasattr(genai_types, "GenerateContentConfig"):
            config = genai_types.GenerateContentConfig(**config_kwargs)
        else:
            try:
                from google.genai import types as gtypes
                config = gtypes.GenerateContentConfig(**config_kwargs)
            except Exception:
                config = config_kwargs

    generate_kwargs = {
        "model": model_name,
        "contents": prompt,
    }
    if config is not None:
        generate_kwargs["config"] = config

    is_mock = isinstance(getattr(genai, "Client", None), (Mock, MagicMock))
    if not is_mock:
        client = get_gemini_client(api_key, timeout=timeout)

    for attempt in range(
        1,
        max_retries + 1,
    ):
        try:
            if is_mock:
                with genai.Client(**client_kwargs) as c:
                    response = c.models.generate_content(**generate_kwargs)
            else:
                response = client.models.generate_content(**generate_kwargs)

            response_text = getattr(
                response,
                "text",
                None,
            )

            if not response_text:
                raise ValueError(
                    "Gemini returned an empty response."
                )

            response_text = (
                str(response_text).strip()
            )

            if not response_text:
                raise ValueError(
                    "Gemini returned empty text."
                )

            return response_text

        except Exception as error:
            error_text = str(error)
            error_lower = error_text.lower()

            status_code = getattr(
                error,
                "status_code",
                None,
            )

            if status_code is None:
                status_code = getattr(
                    error,
                    "code",
                    None,
                )

            retryable = (
                status_code
                in retryable_status_codes
                or any(
                    message in error_lower
                    for message
                    in retryable_messages
                )
            )

            if (
                retryable
                and attempt < max_retries
                and max_retries > 1
            ):
                wait_time = min(8.0, 2.0 * (1.5 ** attempt)) + random.uniform(0.1, 1.0)

                resp_obj = getattr(error, "response", None)
                headers = getattr(resp_obj, "headers", None) or getattr(error, "headers", None)
                retry_after_val = None
                if headers and hasattr(headers, "get"):
                    try:
                        raw_ra = headers.get("Retry-After") or headers.get("retry-after")
                        if raw_ra is not None:
                            retry_after_val = float(str(raw_ra).strip())
                    except (TypeError, ValueError):
                        pass

                if retry_after_val is not None and retry_after_val > 0:
                    wait_time = retry_after_val + random.uniform(0.1, 0.5)
                else:
                    retry_match = re.search(
                        (
                            r"(?:retry|try again)"
                            r"(?:\s+in| after)?"
                            r"\s+(\d+(?:\.\d+)?)"
                            r"\s*s"
                        ),
                        error_lower,
                    )

                    if retry_match:
                        try:
                            wait_time = (
                                float(
                                    retry_match.group(1)
                                )
                                + 1.0
                                + random.uniform(0.1, 0.5)
                            )
                        except (TypeError, ValueError):
                            pass

                print(
                    (
                        "[GEMINI RETRY] "
                        f"Attempt {attempt}/"
                        f"{max_retries} failed: "
                        f"{error_text}"
                    ),
                    flush=True,
                )
                print(
                    (
                        "[GEMINI RETRY] "
                        f"Waiting {wait_time:.2f}s..."
                    ),
                    flush=True,
                )

                time.sleep(wait_time)
                continue

            print(
                (
                    "[GEMINI ERROR] "
                    f"Model: {model_name}"
                ),
                flush=True,
            )
            print(
                (
                    "[GEMINI ERROR] "
                    f"{type(error).__name__}: "
                    f"{error_text}"
                ),
                flush=True,
            )

            return "{}"

    print(
        (
            "[GEMINI ERROR] "
            "Maximum retry count reached."
        ),
        flush=True,
    )

    return "{}"

def call_g4f(prompt, model_name="gpt-4o-mini", timeout=None, max_retries=3):
    if not HAS_G4F:
        raise ImportError("A biblioteca 'g4f' não está instalada. Instale com: pip install g4f")
    
    max_retries = 3 if max_retries is None else int(max_retries)
    base_wait = 5

    if max_retries <= 0:
        return "{}"
    
    for attempt in range(max_retries):
        try:
            create_kwargs = {
                "model": model_name,
                "messages": [{"role": "user", "content": prompt}],
            }
            if timeout is not None:
                create_kwargs["timeout"] = timeout

            response = g4f.ChatCompletion.create(**create_kwargs)
            
            if isinstance(response, dict):
                if 'error' in response:
                    raise Exception(f"API Error: {response['error']}")
                if 'choices' in response and isinstance(response['choices'], list):
                    if len(response['choices']) > 0:
                         content = response['choices'][0].get('message', {}).get('content', '')
                         if content:
                             return content
                if not response:
                     raise ValueError("Empty Dict response")

                return json.dumps(response)

            if not response:
                print(f"[WARN] G4F retornou resposta vazia. Tentativa {attempt+1}/{max_retries}")
                if attempt < max_retries - 1 and max_retries > 1:
                    time.sleep(base_wait)
                continue
            
            if isinstance(response, str):
                return response

            try:
                return json.dumps(response, ensure_ascii=False)
            except:
                return str(response)
            
        except Exception as e:
            print(f"[WARN] Erro na API do G4F (Tentativa {attempt+1}/{max_retries}): {e}")
            if attempt < max_retries - 1 and max_retries > 1:
                wait_time = base_wait * (2 ** attempt)
                time.sleep(wait_time)
            
    print(f"Falha crítica após {max_retries} tentativas no G4F.")
    return "{}"

DEFAULT_CUSTOM_API_MAX_TOKENS = 131072
_CUSTOM_API_MAX_TOKENS_FALLBACKS = (65536, 16384)
_MAX_TOKENS_ERROR_KEYS = ("max_tokens", "max_completion_tokens", "max_output_tokens")
_MAX_TOKENS_LIMIT_PATTERNS = (
    re.compile(r"\[\s*\d+\s*,\s*(\d+(?:,\d{3})*)\s*\]", re.IGNORECASE),
    re.compile(r"less\s+than\s+or\s+equal\s+to\s+(\d+(?:,\d{3})*)", re.IGNORECASE),
    re.compile(r"at\s+most\s+(\d+(?:,\d{3})*)", re.IGNORECASE),
    re.compile(r"cannot\s+exceed\s+(\d+(?:,\d{3})*)", re.IGNORECASE),
    re.compile(
        r"maximum\s+(?:allowed\s+)?(?:output\s+)?tokens?(?:\s+(?:is|of|:))?\s+(\d+(?:,\d{3})*)",
        re.IGNORECASE,
    ),
    re.compile(
        r"exceeds\b[^\n]{0,80}?(?:limit|max\w*)\s+(?:of\s+)?(\d+(?:,\d{3})*)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bmax(?:_completion|_output)?(?:_tokens|\s+tokens)?\s*(?:<=|is|:)\s*(\d+(?:,\d{3})*)",
        re.IGNORECASE,
    ),
    re.compile(r"<=\s*(\d+(?:,\d{3})*)", re.IGNORECASE),
)


def _extract_max_tokens_limit(error_text: str, current_max: int) -> Optional[int]:
    """Extract an explicit upper bound for max_tokens from a provider 400 error body."""
    if not error_text:
        return None
    for pattern in _MAX_TOKENS_LIMIT_PATTERNS:
        for match in pattern.finditer(error_text):
            try:
                limit = int(match.group(1).replace(",", ""))
            except ValueError:
                continue
            if 1 <= limit < current_max:
                return limit
    return None


def call_custom_api(prompt, base_url, api_key="", model_name="gpt-4o-mini", timeout=360, max_tokens=DEFAULT_CUSTOM_API_MAX_TOKENS, response_mime_type=None, max_retries: int = 1):
    """
    Calls any OpenAI-compatible API endpoint (Ollama, LM Studio, vLLM, Groq, DeepSeek, OpenAI, etc.).
    Supports structured JSON mode, 400 response_format/max_tokens fallback, exponential jitter retries, and session pooling.
    """
    import requests
    base_url = str(base_url or "").strip().rstrip("/")
    if not base_url:
        raise ValueError("Custom API Base URL is empty.")

    if not base_url.endswith("/chat/completions"):
        endpoint = f"{base_url}/chat/completions"
    else:
        endpoint = base_url

    headers = {
        "Content-Type": "application/json"
    }
    if api_key and str(api_key).strip():
        headers["Authorization"] = f"Bearer {str(api_key).strip()}"

    payload = {
        "model": model_name or "gpt-4o-mini",
        "messages": [
            {"role": "user", "content": prompt}
        ],
        "temperature": 0.5,
        "max_tokens": max_tokens or DEFAULT_CUSTOM_API_MAX_TOKENS,
    }
    if response_mime_type == "application/json":
        payload["response_format"] = {"type": "json_object"}

    def _do_post(pld):
        post_func = getattr(requests, "post", None)
        if isinstance(post_func, (Mock, MagicMock)):
            return requests.post(endpoint, json=dict(pld), headers=headers, timeout=timeout)
        session = get_http_session()
        return session.post(endpoint, json=dict(pld), headers=headers, timeout=timeout)

    max_retries = max(1, int(max_retries or 1))
    retryable_status_codes = {429, 500, 502, 503, 504}
    tried_rf = False
    tried_max_tokens = set()
    max_tokens_fallbacks_used = 0
    max_tokens_fallback_cap = len(_CUSTOM_API_MAX_TOKENS_FALLBACKS)

    for attempt in range(1, max_retries + 1):
        try:
            response = _do_post(payload)

            # Strategy 5: bounded HTTP 400 fallbacks (response_format and max_tokens)
            while response.status_code == 400:
                resp_text = str(getattr(response, "text", "") or "")
                resp_lower = resp_text.lower()

                if not tried_rf and "response_format" in payload and "response_format" in resp_lower:
                    tried_rf = True
                    print("[WARN] Custom API rejected response_format: retrying once without it.", flush=True)
                    payload.pop("response_format", None)
                    response = _do_post(payload)
                    continue

                if (
                    "max_tokens" in payload
                    and max_tokens_fallbacks_used < max_tokens_fallback_cap
                    and any(key in resp_lower for key in _MAX_TOKENS_ERROR_KEYS)
                ):
                    current_max = payload["max_tokens"]
                    tried_max_tokens.add(current_max)
                    next_val = _extract_max_tokens_limit(resp_text, current_max)
                    if next_val is None or next_val in tried_max_tokens:
                        candidates = [
                            val for val in _CUSTOM_API_MAX_TOKENS_FALLBACKS
                            if val < current_max and val not in tried_max_tokens
                        ]
                        next_val = max(candidates) if candidates else None
                    if next_val is not None:
                        tried_max_tokens.add(next_val)
                        max_tokens_fallbacks_used += 1
                        print(
                            f"[WARN] Custom API rejected max_tokens={current_max}: retrying with max_tokens={next_val}.",
                            flush=True,
                        )
                        payload["max_tokens"] = next_val
                        response = _do_post(payload)
                        continue

                break

            if response.status_code == 200:
                data = response.json()
                choices = data.get("choices", [])
                if choices and isinstance(choices, list):
                    choice = choices[0]
                    finish_reason = choice.get("finish_reason")
                    msg = choice.get("message", {})
                    content = msg.get("content") or ""
                    if finish_reason == "length" and not str(content).strip():
                        print("[WARN] Custom API response was truncated due to token limit (finish_reason=length). Consider using a direct instruct model or increasing token limit.")
                    if content:
                        return content
                return json.dumps(data)

            if response.status_code in retryable_status_codes and attempt < max_retries:
                wait_time = min(8.0, 2.0 * (1.5 ** attempt)) + random.uniform(0.1, 1.0)
                try:
                    resp_headers = getattr(response, "headers", None)
                    if resp_headers and hasattr(resp_headers, "get"):
                        raw_ra = resp_headers.get("Retry-After") or resp_headers.get("retry-after")
                        if raw_ra is not None:
                            ra_val = float(str(raw_ra).strip())
                            if ra_val > 0:
                                wait_time = ra_val + random.uniform(0.1, 0.5)
                except (TypeError, ValueError):
                    pass

                print(f"[CUSTOM API RETRY] HTTP {response.status_code}. Retrying ({attempt}/{max_retries}) in {wait_time:.2f}s...", flush=True)
                time.sleep(wait_time)
                continue

            raise RuntimeError(f"Custom API failed ({response.status_code}): {getattr(response, 'text', '')}")

        except (requests.RequestException, ConnectionError) as err:
            if attempt < max_retries:
                wait_time = min(8.0, 2.0 * (1.5 ** attempt)) + random.uniform(0.1, 1.0)
                print(f"[CUSTOM API RETRY] Transient error '{err}'. Retrying ({attempt}/{max_retries}) in {wait_time:.2f}s...", flush=True)
                time.sleep(wait_time)
                continue
            raise

def verify_ai_connection(backend, base_url="", api_key="", model_name=""):
    """
    Tests connectivity to the chosen AI backend.
    Returns (success: bool, message: str).
    """
    import time
    start_time = time.time()

    if backend == "custom":
        import requests
        base_url = str(base_url or "").strip().rstrip("/")
        if not base_url:
            return False, "Base URL cannot be empty."

        endpoint = base_url if base_url.endswith("/chat/completions") else f"{base_url}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if api_key and str(api_key).strip():
            headers["Authorization"] = f"Bearer {str(api_key).strip()}"

        model = model_name or "default"
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": "ping"}],
            "max_tokens": 5
        }

        try:
            post_func = getattr(requests, "post", None)
            if isinstance(post_func, (Mock, MagicMock)):
                resp = requests.post(endpoint, json=payload, headers=headers, timeout=10)
            else:
                session = get_http_session()
                resp = session.post(endpoint, json=payload, headers=headers, timeout=10)
            latency_ms = int((time.time() - start_time) * 1000)
            if resp.status_code == 200:
                return True, f"Connected to {model}! ({latency_ms}ms)"
            return False, f"HTTP {resp.status_code}: {resp.text[:120]}"
        except Exception as e:
            return False, f"Connection failed: {str(e)}"

    elif backend == "gemini":
        if not HAS_GEMINI:
            return False, "google-genai package not installed."
        if not api_key:
            return False, "Gemini API key is required."
        try:
            is_mock = isinstance(getattr(genai, "Client", None), (Mock, MagicMock))
            if is_mock:
                with genai.Client(api_key=api_key.strip()) as client:
                    resp = client.models.generate_content(
                        model=model_name or "gemini-2.5-flash-lite-preview-09-2025",
                        contents="ping"
                    )
            else:
                client = get_gemini_client(api_key.strip())
                resp = client.models.generate_content(
                    model=model_name or "gemini-2.5-flash-lite-preview-09-2025",
                    contents="ping"
                )
            latency_ms = int((time.time() - start_time) * 1000)
            if getattr(resp, "text", None):
                return True, f"Connected to Gemini! ({latency_ms}ms)"
            return False, "Gemini returned empty response."
        except Exception as e:
            return False, f"Gemini error: {str(e)}"

    return True, f"Backend '{backend}' ready."

def load_transcript(project_folder):
    """Parses input.tsv or input.srt from the project folder."""
    input_tsv = os.path.join(project_folder, 'input.tsv')
    input_srt = os.path.join(project_folder, 'input.srt')

    transcript_segments = []
    
    # Try to load TSV first (more reliable time)
    if os.path.exists(input_tsv):
        try:
            with open(input_tsv, 'r', encoding='utf-8') as f:
                # Skip header
                lines = f.readlines()[1:] 
                for line in lines:
                    parts = line.strip().split('\t')
                    if len(parts) >= 3:
                        start_ms = float(parts[0])
                        end_ms = float(parts[1])
                        text = parts[2]
                        transcript_segments.append({
                            'start': start_ms / 1000.0, 
                            'end': end_ms / 1000.0, 
                            'text': text
                        })
        except Exception as e:
            print(f"Error parsing TSV: {e}")

    # Fallback to SRT parser if TSV empty/failed
    if not transcript_segments and os.path.exists(input_srt):
         with open(input_srt, 'r', encoding='utf-8') as f:
             srt_content = f.read()
         pattern = re.compile(r'(\d+)\n(\d{2}:\d{2}:\d{2},\d{3}) --> (\d{2}:\d{2}:\d{2},\d{3})\n((?:(?!\n\n).)*)', re.DOTALL)
         matches = pattern.findall(srt_content)
         
         def srt_time_to_seconds(t_str):
             h, m, s = t_str.replace(',', '.').split(':')
             return int(h) * 3600 + int(m) * 60 + float(s)

         for m in matches:
             start_sec = srt_time_to_seconds(m[1])
             end_sec = srt_time_to_seconds(m[2])
             text = m[3].replace('\n', ' ')
             transcript_segments.append({'start': start_sec, 'end': end_sec, 'text': text})

    if not transcript_segments:
        raise ValueError("Could not parse transcript from TSV or SRT.")
    
    return transcript_segments

def parse_time_ref(ref_time_str: Any) -> float:
    """
    Robustly parses time tags into float seconds.
    Supports:
      - '01:15:30' / '1:15:30.500' -> 4530.5s
      - '15:30' / '05:20' -> 930.0s / 320.0s
      - '(120s)' / '120s' / '120.5' -> 120.5s
      - numeric int / float
    """
    if ref_time_str is None:
        return 0.0
    if isinstance(ref_time_str, (int, float)):
        return max(0.0, float(ref_time_str))

    cleaned = str(ref_time_str).strip("()s \t\r\n")
    if not cleaned:
        return 0.0

    # 1. Check for HH:MM:SS or MM:SS
    if ":" in cleaned:
        parts = cleaned.split(":")
        try:
            if len(parts) == 3:
                h = float(parts[0])
                m = float(parts[1])
                s = float(parts[2])
                return max(0.0, round(h * 3600.0 + m * 60.0 + s, 3))
            elif len(parts) == 2:
                m = float(parts[0])
                s = float(parts[1])
                return max(0.0, round(m * 60.0 + s, 3))
        except (ValueError, TypeError):
            pass

    # 2. Check for numeric seconds with optional decimal
    match = re.search(r"(\d+(?:\.\d+)?)", cleaned)
    if match:
        try:
            return max(0.0, float(match.group(1)))
        except (ValueError, TypeError):
            pass

    return 0.0

def process_segments(raw_segments, transcript_segments, min_duration, max_duration, output_count=None):
    """
    Aligns raw AI segments (with reference tags) to actual transcript timestamps.
    Applies constraints, validation, and deduplication.
    """
    
    all_segments = raw_segments
    tempo_minimo = min_duration
    tempo_maximo = max_duration
    
    # Sort segments by score (descending)
    try:
        all_segments.sort(key=lambda x: int(x.get('score', 0)), reverse=True)
    except:
        pass

    # --- POST-PROCESSING: Match Text to Timestamps ---
    processed_segments = []
    
    print(f"[DEBUG] Matching {len(all_segments)} raw segments to timestamps...")
    
    for seg in all_segments:
        try:
            # 1. Parse Reference Time
            ref_time_str = seg.get('start_time_ref', '(0s)')
            ref_time_val = parse_time_ref(ref_time_str)
                
            # Find segment index closest to ref_time
            start_idx = 0
            min_diff = 999999
            for i, s in enumerate(transcript_segments):
                diff = abs(s['start'] - ref_time_val)
                if diff < min_diff:
                    min_diff = diff
                    start_idx = i
                if s['start'] > ref_time_val + 25: 
                    break
            
            # Backtrack
            start_idx = max(0, start_idx - 10)
            
            # 2. Find Exact Start Text
            start_text_target = seg.get('start_text', '').lower().strip()
            # Normalize
            start_text_target = re.sub(r'[^\w\s]', '', start_text_target)
            
            final_start_time = -1
            match_start_idx = -1
            
            # Search window
            search_start = max(0, start_idx - 50)
            search_limit = min(len(transcript_segments), start_idx + 200)
            
            for i in range(search_start, search_limit):
                s_text = transcript_segments[i]['text'].lower()
                s_text = re.sub(r'[^\w\s]', '', s_text)
                
                # Check for partial match
                if start_text_target and (start_text_target in s_text or s_text in start_text_target):
                    final_start_time = transcript_segments[i]['start']
                    match_start_idx = i
                    break
            
            # Global fallback if start text was not matched in local window
            if final_start_time == -1 and start_text_target:
                for i, t_seg in enumerate(transcript_segments):
                    s_text = re.sub(r'[^\w\s]', '', t_seg.get('text', '').lower())
                    if start_text_target in s_text or s_text in start_text_target:
                        final_start_time = t_seg['start']
                        match_start_idx = i
                        break

            # Fallback
            if final_start_time == -1:
                final_start_time = transcript_segments[start_idx]['start'] if start_idx < len(transcript_segments) else ref_time_val
                match_start_idx = start_idx

            # 3. Find End Text
            end_text_target = seg.get('end_text', '').lower().strip()
            end_text_target = re.sub(r'[^\w\s]', '', end_text_target)
            
            final_end_time = -1
            
            if match_start_idx != -1:
                search_end_limit = min(len(transcript_segments), match_start_idx + 200)
                
                for i in range(match_start_idx, search_end_limit):
                    s_text = transcript_segments[i]['text'].lower()
                    s_text = re.sub(r'[^\w\s]', '', s_text)
                    
                    if end_text_target and (end_text_target in s_text or s_text in end_text_target):
                         final_end_time = transcript_segments[i]['end']
                         break
            
            # Fallback End Time
            if final_end_time == -1:
                 final_end_time = final_start_time + tempo_minimo 
            
            # Calculate Duration
            duration = final_end_time - final_start_time
            
            # Validate Duration (Min)
            if duration < tempo_minimo: 
                print(f"[WARN] Segmento menor que duration min ({duration:.2f}s < {tempo_minimo}s). Estendendo para {tempo_minimo}s.")
                duration = tempo_minimo
                final_end_time = final_start_time + duration
            
            # Validate Duration (Max)
            if duration > tempo_maximo:
                print(f"[WARN] Segmento excede max duration ({duration:.2f}s > {tempo_maximo}s). Cortando para {tempo_maximo}s.")
                final_end_time = final_start_time + tempo_maximo
                duration = tempo_maximo

            # Construct Final Segment
            title = seg.get('title', 'Viral Segment')
            hook_title = extract_hook_title_from_response(seg.get('hook_title') or title or 'VIRAL HOOK', fallback=title or 'VIRAL HOOK')

            raw_rubric = seg.get("rubric")
            raw_score = seg.get("score") or 80
            try:
                raw_score_int = int(round(float(raw_score)))
            except Exception:
                raw_score_int = 80

            if virality_rubric:
                score_val, normalized_rubric = virality_rubric.compute_composite_score(
                    raw_rubric,
                    audio_energy=75.0,  # default if audio energy not precomputed
                    user_verdict=seg.get("reasoning")
                ) if raw_rubric else (raw_score_int, virality_rubric.normalize_rubric_dict(None, raw_score_int))
            else:
                score_val = raw_score_int
                normalized_rubric = raw_rubric

            segment_dict = {
                "title": title,
                "hook_title": hook_title,
                "start_time": final_start_time,
                "end_time": final_end_time,
                "hook": seg.get('hook') or title, 
                "reasoning": seg.get('reasoning', ''),
                "score": score_val,
                "rubric": normalized_rubric,
                "duration": duration
            }
            if "broll_items" in seg and isinstance(seg["broll_items"], list):
                try:
                    from scripts.broll_engine import normalize_broll_items
                    segment_dict["broll_items"] = normalize_broll_items(seg["broll_items"], max_items=3, min_gap=3.0)
                except Exception:
                    segment_dict["broll_items"] = []
            processed_segments.append(segment_dict)

        except Exception as e:
            print(f"[WARN] Error processing segment {seg}: {e}")
            continue

    # Deduplication
    unique_segments = []
    processed_segments.sort(key=lambda x: int(x.get('score', 0)), reverse=True)
    
    for candidate in processed_segments:
        is_dup = False
        for existing in unique_segments:
            s1, e1 = candidate['start_time'], candidate['end_time']
            # Simple float equality isn't safe, but max/min handles it
            s2, e2 = existing['start_time'], existing['end_time']
            
            overlap_start = max(s1, s2)
            overlap_end = min(e1, e2)
            
            if overlap_end > overlap_start:
                intersection = overlap_end - overlap_start
                if intersection > 5: # more than 5 seconds overlap
                    is_dup = True
                    print(f"[DEBUG] Dropping overlap: '{candidate.get('title')}' ({s1:.1f}-{e1:.1f}) overlaps with '{existing.get('title')}' ({s2:.1f}-{e2:.1f}) by {intersection:.1f}s")
                    break
        if not is_dup:
            unique_segments.append(candidate)

    all_segments = unique_segments
    print(f"[DEBUG] Finished processing. {len(all_segments)} segments valid.")

    if output_count and len(all_segments) > output_count:
        print(f"Filtrando os top {output_count} segmentos de {len(all_segments)} candidatos encontrados nos chunks.")
        all_segments = all_segments[:output_count]

    final_result = {"segments": all_segments}
    
    # Validação básica de que temos start_time
    validated_segments = []
    for seg in final_result['segments']:
        if 'start_time' in seg:
             validated_segments.append(seg)
    
    final_result['segments'] = validated_segments
    
    return final_result


def create(num_segments, viral_mode, themes, tempo_minimo, tempo_maximo, ai_mode="manual", api_key=None, project_folder="tmp", chunk_size_arg=None, model_name_arg=None, prompt_file_arg=None, base_url_arg=None):
    quantidade_de_virals = num_segments

    # 1. Load Transcript
    transcript_segments = load_transcript(project_folder)

    # 2. Pre-process Content
    formatted_content = preprocess_transcript_for_ai(transcript_segments)
    content = formatted_content

    # Load Config and Prompt
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    config_path = os.path.join(base_dir, 'api_config.json')
    default_prompt_path = os.path.join(base_dir, 'prompt.txt')
    prompt_path = prompt_file_arg if prompt_file_arg else default_prompt_path

    config = {
        "selected_api": "gemini",
        "gemini": {
            "api_key": "",
            "model": "gemini-2.5-flash-lite-preview-09-2025",
            "chunk_size": 15000
        },
        "g4f": {
            "model": "gpt-4o-mini",
            "chunk_size": 2000
        }
    }

    if os.path.exists(config_path):
        try:
            with open(config_path, 'r', encoding='utf-8') as f:
                loaded_config = json.load(f)
                if "gemini" in loaded_config: config["gemini"].update(loaded_config["gemini"])
                if "g4f" in loaded_config: config["g4f"].update(loaded_config["g4f"])
                if "selected_api" in loaded_config: config["selected_api"] = loaded_config["selected_api"]
        except Exception as e:
            print(f"Erro ao ler api_config.json: {e}")

    # Config Vars
    current_chunk_size = 15000
    model_name = ""
    
    if ai_mode == "gemini":
        cfg_chunk = config["gemini"].get("chunk_size", 15000)
        current_chunk_size = chunk_size_arg if chunk_size_arg and int(chunk_size_arg) > 0 else cfg_chunk
        cfg_model = config["gemini"].get("model", "gemini-2.5-flash-lite-preview-09-2025")
        model_name = model_name_arg if model_name_arg else cfg_model
        if not api_key: api_key = config["gemini"].get("api_key", "")
            
    elif ai_mode == "g4f":
        cfg_chunk = config["g4f"].get("chunk_size", 2000)
        current_chunk_size = chunk_size_arg if chunk_size_arg and int(chunk_size_arg) > 0 else cfg_chunk
        cfg_model = config["g4f"].get("model", "gpt-4o-mini")
        model_name = model_name_arg if model_name_arg else cfg_model

    elif ai_mode == "local":
        current_chunk_size = chunk_size_arg if chunk_size_arg and int(chunk_size_arg) > 0 else 3000
        model_name = model_name_arg if model_name_arg else ""

    elif ai_mode == "custom":
        current_chunk_size = chunk_size_arg if chunk_size_arg and int(chunk_size_arg) > 0 else 15000
        model_name = model_name_arg if model_name_arg else "gpt-4o-mini"
        base_url = base_url_arg or config.get("custom", {}).get("base_url", "http://localhost:11434/v1")
    system_prompt_template = ""

    if prompt_path and os.path.exists(prompt_path):
        print(f"[INFO] Loading prompt template from: {prompt_path}")
        with open(prompt_path, 'r', encoding='utf-8') as f:
            system_prompt_template = f.read()
    elif os.path.exists(default_prompt_path):
        print(f"[WARN] Prompt file not found: {prompt_path}. Falling back to: {default_prompt_path}")
        with open(default_prompt_path, 'r', encoding='utf-8') as f:
            system_prompt_template = f.read()
    else:
        print("Warning: prompt.txt not found. Using built-in prompt.")
        system_prompt_template = """You are a World-Class Viral Video Editor.
{context_instruction}
Analyze the transcript below with time tags (XXs). Find {amount} viral segments.
Constraints: Each segment MUST be between {min_duration} seconds and {max_duration} seconds.
IMPORTANT: Output "Title", "Hook Title", and "Reasoning" in the SAME LANGUAGE as the transcript (e.g., if transcript is Indonesian, output Indonesian).

MOTION B-ROLL INSTRUCTIONS (SLEEK MINIMALIST GLASS OVERLAYS):
Optionally suggest 1-2 contextual sleek motion graphic overlays ("broll_items") per segment:
- TRANSCRIPT-FIRST TIMING (CRITICAL): Always provide "trigger_phrase" with the EXACT 2 to 4 consecutive spoken words from the transcript where this B-roll should appear (e.g. "naik 85 persen", "kunci sukses"). This guarantees millisecond-accurate audio sync!
- Templates: "sleek_stat_badge" (or "stat_counter"), "sleek_quote_card" (or "quote_card"), "sleek_step_list" (or "point_highlight"), "sleek_keyword_pill" (or "vox_headline_punch"), "vox_versus_split", "vox_explainer_def", "vox_bar_chart".
Vary the template_id according to the content context!

TRANSCRIPT:
{transcript_chunk}
OUTPUT JSON ONLY:
{json_template}"""

    json_template = '''
            { "segments" :
                [
                    {
                        "start_text": "Exact first 5-10 words of the segment",
                        "end_text": "Exact last 5-10 words of the segment",
                        "start_time_ref": "Value of closest (XXs) tag",
                        "title": "Viral Segment Title (Same Language as Transcript)",
                        "hook_title": "High-converting, curiosity-inducing hook headline in ALL CAPS (strictly 3 to 6 words, e.g., 'RAHASIA CUAN DARI AI?!')",
                        "reasoning": "Why this is viral? Hook? Value? (Same Language as Transcript)",
                        "score": 95,
                        "broll_items": [
                            {
                                "trigger_phrase": "naik 85 persen",
                                "start_offset": 5.0,
                                "duration": 3.5,
                                "template_id": "sleek_stat_badge",
                                "data": {
                                    "target_number": "85",
                                    "suffix": "%",
                                    "label": "Lonjakan Bisnis"
                                }
                            }
                        ]
                    }
                ]
            }
        '''

    # Chunking
    chunk_size = int(current_chunk_size)
    overlap_size = max(1000, int(chunk_size * 0.1))
    
    chunks = []
    start = 0
    content_len = len(content)

    print(f"[DEBUG] Chunking content (Size: {content_len}) with Chunk Size: {chunk_size} and Overlap: {overlap_size}")

    while start < content_len:
        end = min(start + chunk_size, content_len)
        if end < content_len:
            last_space = content.rfind(' ', start, end)
            if last_space != -1 and last_space > start:
                end = last_space
        chunk_text = content[start:end]
        if chunk_text.strip():
            chunks.append(chunk_text)
        if end >= content_len:
            break
        next_start = max(start + 1, end - overlap_size)
        safe_space = content.rfind(' ', start, next_start)
        if safe_space != -1:
            start = safe_space + 1
        else:
            start = next_start

    if viral_mode:
        virality_instruction = f"""analyze the segment for potential virality and identify {quantidade_de_virals} most viral segments from the transcript"""
    else:
        virality_instruction = f"""analyze the segment for potential virality and identify {quantidade_de_virals} the best parts based on the list of themes {themes}."""

    output_texts = []
    for i, chunk in enumerate(chunks):
        context_instruction = ""
        if len(chunks) > 1:
            context_instruction = f"Part {i+1} of {len(chunks)}. "
        
        try:
            prompt = system_prompt_template.format(
                context_instruction=context_instruction,
                virality_instruction=virality_instruction,
                min_duration=tempo_minimo,
                max_duration=tempo_maximo,
                transcript_chunk=chunk,
                json_template=json_template,
                amount=quantidade_de_virals
            )
        except KeyError as e:
            prompt = system_prompt_template
            prompt = prompt.replace("{context_instruction}", context_instruction)
            prompt = prompt.replace("{virality_instruction}", virality_instruction)
            prompt = prompt.replace("{min_duration}", str(tempo_minimo))
            prompt = prompt.replace("{max_duration}", str(tempo_maximo))
            prompt = prompt.replace("{transcript_chunk}", chunk)
            prompt = prompt.replace("{json_template}", json_template)
            prompt = prompt.replace("{amount}", str(quantidade_de_virals))

        output_texts.append(prompt)

    try:
        full_prompt_path = os.path.join(project_folder, "prompt_full.txt")
        full_prompt = system_prompt_template
        full_prompt = full_prompt.replace("{context_instruction}", "Full Video Transcript Analysis")
        full_prompt = full_prompt.replace("{virality_instruction}", virality_instruction)
        full_prompt = full_prompt.replace("{min_duration}", str(tempo_minimo))
        full_prompt = full_prompt.replace("{max_duration}", str(tempo_maximo))
        full_prompt = full_prompt.replace("{transcript_chunk}", content) 
        full_prompt = full_prompt.replace("{json_template}", json_template)
        full_prompt = full_prompt.replace("{amount}", str(quantidade_de_virals))
        
        with open(full_prompt_path, "w", encoding="utf-8") as f:
            f.write(full_prompt)
    except Exception as e:
        print(f"[WARN] Could not save prompt_full.txt: {e}")

    all_raw_segments = []

    print(f"Processando {len(output_texts)} chunks usando modo: {ai_mode.upper()}")

    local_llm_instance = None
    if ai_mode == "local":
        if not HAS_LLAMA_CPP:
            print("Error: llama-cpp-python not installed. Please install it to use Local mode.")
            return {"segments": []}
            
        models_dir = os.path.join(base_dir, 'models')
        model_path = os.path.join(models_dir, model_name)
        if not os.path.exists(model_path):
             if os.path.exists(model_name):
                 model_path = model_name
             else:
                 print(f"Error: Model not found at {model_path}")
                 return {"segments": []}
        
        print(f"[INFO] Loading Local Model: {os.path.basename(model_path)} (This may take a while)...")
        try:
            local_llm_instance = Llama(
                model_path=model_path,
                n_gpu_layers=-1, 
                n_ctx=8192,
                verbose=False
            )
        except Exception as e:
            print(f"Failed to load model: {e}")
            return {"segments": []}

    # Pre-save prompt files
    for i, prompt in enumerate(output_texts):
        manual_prompt_path = os.path.join(project_folder, f"prompt_part_{i+1}.txt")
        try:
            with open(manual_prompt_path, "w", encoding="utf-8") as f:
                f.write(prompt)
        except Exception as e:
            print(f"[ERRO] Falha ao salvar prompt.txt: {e}")

    def _process_single_chunk(i: int, prompt: str) -> Tuple[int, List[Dict[str, Any]]]:
        response_text = ""
        manual_prompt_path = os.path.join(project_folder, f"prompt_part_{i+1}.txt")

        if ai_mode == "manual":
            print(f"\n[INFO] O prompt foi salvo em: {manual_prompt_path}")
            print("\n" + "="*60)
            print(f"CHUNK {i+1}/{len(output_texts)}")
            print("="*60)
            print("COPIE O PROMPT ABAIXO (OU DO ARQUIVO GERADO) E COLE NA SUA IA PREFERIDA:")
            print("-" * 20)
            print(prompt)
            print("-" * 20)
            print("="*60)
            print("Cole o JSON de resposta abaixo e pressione ENTER.")
            print("Dica: Se o JSON tiver múltiplas linhas, tente colar tudo de uma vez ou minificado.")
            print("Se preferir, digite 'file' para ler de um arquivo 'tmp/response.json'.")
            
            user_input = input("JSON ou 'file': ")
            
            if user_input.lower() == 'file':
                try:
                    response_json_path = os.path.join(project_folder, 'response.json')
                    with open(response_json_path, 'r', encoding='utf-8') as rf:
                        response_text = rf.read()
                except FileNotFoundError:
                    print(f"Arquivo {response_json_path} não encontrado.")
            else:
                response_text = user_input
                if response_text.strip().startswith("{") and not response_text.strip().endswith("}"):
                    print("Parece incompleto. Cole o resto e dê Enter (ou Ctrl+C para cancelar):")
                    try:
                        rest = sys.stdin.read() 
                        response_text += rest
                    except:
                        pass

        elif ai_mode == "gemini":
            print(f"Enviando chunk {i+1} para o Gemini (Model: {model_name})...", flush=True)
            response_text = call_gemini(
                prompt,
                api_key,
                model_name=model_name,
                response_mime_type="application/json",
            )
        elif ai_mode == "g4f":
            print(f"Enviando chunk {i+1} para o G4F (Model: {model_name})...", flush=True)
            response_text = call_g4f(prompt, model_name=model_name)
        elif ai_mode == "local" and local_llm_instance:
            print(f"Processing chunk {i+1} with Local LLM...", flush=True)
            try:
                output = local_llm_instance.create_chat_completion(
                    messages=[
                        {"role": "system", "content": "You are a helpful assistant that outputs only JSON."},
                        {"role": "user", "content": prompt}
                    ],
                    max_tokens=4096,
                    temperature=0.7
                )
                response_text = output['choices'][0]['message']['content']
            except Exception as e:
                print(f"Error evaluating local model: {e}", flush=True)
                response_text = "{}"
        elif ai_mode == "custom":
            print(f"Enviando chunk {i+1} para Custom API (Base: {base_url}, Model: {model_name})...", flush=True)
            try:
                response_text = call_custom_api(
                    prompt,
                    base_url=base_url,
                    api_key=api_key,
                    model_name=model_name,
                    max_tokens=DEFAULT_CUSTOM_API_MAX_TOKENS,
                    response_mime_type="application/json",
                    max_retries=3,
                )
            except Exception as e:
                print(f"[ERROR] Custom API call failed: {e}")
                response_text = "{}"

        # --- Save RAW Response for Debugging ---
        try:
            raw_response_path = os.path.join(project_folder, f"response_raw_part_{i+1}.txt")
            with open(raw_response_path, "w", encoding="utf-8") as f:
                f.write(response_text)
            print(f"[DEBUG] Raw response saved to: {raw_response_path}")
        except Exception as e:
            print(f"[WARN] Failed to save raw response: {e}")

        # Processar resposta
        chunk_segments = []
        try:
            data = clean_json_response(response_text)
            chunk_segments = data.get("segments", [])
            print(f"Encontrados {len(chunk_segments)} segmentos neste chunk.")
        except json.JSONDecodeError:
            print(f"Erro: Resposta inválida.")
        except Exception as e:
            print(f"Erro desconhecido ao processar chunk: {e}")

        return i, chunk_segments

    if ai_mode in ("gemini", "g4f", "custom") and len(output_texts) > 1:
        max_workers = min(4, len(output_texts))
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = [executor.submit(_process_single_chunk, i, prompt) for i, prompt in enumerate(output_texts)]
            results = [f.result() for f in concurrent.futures.as_completed(futures)]
        results.sort(key=lambda x: x[0])
        for _, segs in results:
            all_raw_segments.extend(segs)
    else:
        for i, prompt in enumerate(output_texts):
            _, chunk_segments = _process_single_chunk(i, prompt)
            all_raw_segments.extend(chunk_segments)

    # Call the alignment / processing logic
    return process_segments(
        all_raw_segments, 
        transcript_segments, 
        tempo_minimo, 
        tempo_maximo, 
        output_count=quantidade_de_virals
    )