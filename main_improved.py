import os
import sys
import builtins
import functools
import threading
import concurrent.futures

# Explicitly flush all standard output prints immediately with thread safety
_print_lock = threading.Lock()
_raw_print = functools.partial(builtins.print, flush=True)

def _safe_print(*args, **kwargs):
    kwargs.setdefault("flush", True)
    with _print_lock:
        _raw_print(*args, **kwargs)

print = _safe_print
builtins.print = _safe_print

# Suppress unnecessary logs before importing heavy libs
os.environ["ORT_LOGGING_LEVEL"] = "3" 
os.environ["TF_CPP_MIN_LOG_LEVEL"] = "3"

import warnings
warnings.filterwarnings("ignore")

import json
import re
import shutil
import subprocess
import argparse
import time
from scripts import (
    download_video,
    transcribe_video,
    create_viral_segments,
    cut_segments,
    preserve_segments,
    refine_segments,
    transcribe_cuts,
    adjust_subtitles,
    burn_subtitles,
    subtitle_fonts,
    watermark,
    save_json,
    organize_output,
    translate_json,
    smart_clipping,
    gaming_scorer,
    gaming_facecam_detector,
    gaming_split,
)
from i18n.i18n import I18nAuto

# Inicializa sistema de tradução
i18n = I18nAuto()
#
# Configurações de Legenda (ASS Style)
# Cores no formato BGR (Blue-Green-Red) para o ASS
COLORS = {
    "red": "0000FF",  # Red
    "yellow": "00FFFF",   # Yellow
    "green": "00FF00",     # Green
    "white": "FFFFFF",    # White
    "black": "000000",     # Black
    "grey": "808080",     # Grey
}

def get_subtitle_config(config_path=None):
    """
    Returns the subtitle configuration dictionary.
    Can be expanded to load from a JSON/YAML file in the future.
    """
    # Default Config
    base_color_transparency = "00"
    outline_transparency = "00" 
    highlight_color_transparency = "00"
    shadow_color_transparency = "00"
    
    config = {
        "font": (
            subtitle_fonts
            .DEFAULT_FONT_ID
        ),
        "base_size": 30,
        "base_color": f"&H{base_color_transparency}{COLORS['white']}&",
        "highlight_size": 35,
        "words_per_block": 3,
        "gap_limit": 0.5,
        "mode": 'highlight', # Options: 'no_highlight', 'word_by_word', 'highlight'
        "highlight_color": f"&H{highlight_color_transparency}{COLORS['green']}&",
        "vertical_position": 210, # 1=170(top), ... 4=60(default)
        "alignment": 2, # 2=Center
        "bold": 0,
        "italic": 0,
        "underline": 0,
        "strikeout": 0,
        "border_style": 1, # 1=outline, 3=box
        "outline_thickness": 1.5,
        "outline_color": f"&H{outline_transparency}{COLORS['grey']}&",
        "shadow_size": 2,
        "shadow_color": f"&H{shadow_color_transparency}{COLORS['black']}&",
        "remove_punctuation": True,
    }

    if config_path and os.path.exists(config_path):
        try:
            with open(config_path, 'r', encoding='utf-8') as f:
                loaded_config = json.load(f)
                config.update(loaded_config)
                print(i18n("Loaded subtitle config from {}").format(config_path))
        except Exception as e:
            print(i18n("Error loading subtitle config: {}. Using defaults.").format(e))

    resolved_font = (
        subtitle_fonts.resolve_font(
            config.get("font")
        )
    )

    config["font"] = (
        resolved_font["id"]
    )

    print(
        "Subtitle font configuration: "
        f"id={resolved_font['id']} "
        f"family="
        f"{resolved_font['family']!r} "
        f"file="
        f"{resolved_font['filename']}",
        flush=True,
    )
    return config

def interactive_input_int(prompt_text):
    """Solicita um inteiro ao usuário via terminal."""
    while True:
        try:
            value = int(input(i18n(prompt_text)))
            if value > 0:
                return value
            print(i18n("\nError: Number must be greater than 0."))
        except ValueError:
            print(i18n("\nError: The value you entered is not an integer. Please try again."))


def extract_cached_audio(video_path, project_folder):
    """
    Extracts 16kHz mono WAV once into project_folder as audio_16k.wav.
    Returns path to cached audio file, or None if extraction fails.
    """
    if not project_folder:
        return None
    cached_wav = os.path.join(project_folder, "audio_16k.wav")
    if os.path.exists(cached_wav) and os.path.getsize(cached_wav) > 1000:
        return cached_wav

    if not video_path or not os.path.exists(video_path):
        return None

    try:
        smart_clipping.extract_audio_for_transcription(video_path, cached_wav)
        if os.path.exists(cached_wav) and os.path.getsize(cached_wav) > 0:
            return cached_wav
    except Exception as e:
        print(f"[AUDIO CACHE] Notice: Falling back to direct video processing ({e})", flush=True)
    return None

def _load_existing_viral_segments(project_folder):
    """Load existing viral segments from viral_segments.txt or viral_segments.json."""
    if not project_folder:
        return None, None
    for fname in ("viral_segments.txt", "viral_segments.json"):
        cand = os.path.join(project_folder, fname)
        if os.path.exists(cand):
            try:
                with open(cand, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data, cand
            except Exception as e:
                print(i18n("Error loading JSON: {}.").format(e))
    return None, None


def build_parser():
    # Configuração de Argumentos via Linha de Comando (CLI)
    parser = argparse.ArgumentParser(description="ViralCutter CLI")
    parser.add_argument("--url", help="YouTube Video URL")
    parser.add_argument("--gdrive-url", help="Google Drive video URL")
    parser.add_argument("--gdrive-file-id", help="Google Drive file ID selected from Drive Explorer")
    parser.add_argument("--gdrive-file-name", help="Google Drive file name selected from Drive Explorer")
    parser.add_argument("--segments", type=int, help="Number of segments to create")
    parser.add_argument("--viral", action="store_true", help="Enable viral mode")
    parser.add_argument("--themes", help="Comma-separated themes (if not viral mode)")
    parser.add_argument("--burn-only", action="store_true", help="Skip processing and only burn subtitles")
    parser.add_argument("--min-duration", type=int, default=15, help="Minimum segment duration (seconds)")
    parser.add_argument("--max-duration", type=int, default=90, help="Maximum segment duration (seconds)")
    parser.add_argument("--pre-roll", type=float, default=1.25, help="Seconds to add before each selected segment")
    parser.add_argument("--post-roll", type=float, default=0.75, help="Seconds to add after each selected segment")
    parser.add_argument("--model", default="large-v3-turbo", help="Whisper model to use")
    parser.add_argument("--language", default="auto", help="WhisperX language code. Use 'auto' for detection, or force codes like en, id, pt, es.")
    parser.add_argument("--prompt-file", help="Path to AI prompt template file")
    parser.add_argument("--whisper-preset", default="custom", choices=["fast", "balanced", "accurate", "custom"], help="WhisperX transcription preset")
    parser.add_argument("--whisper-batch-size", type=int, help="WhisperX batch size override")
    parser.add_argument("--whisper-chunk-size", type=int, help="WhisperX chunk size override")
    parser.add_argument(
        "--whisper-prompt",
        type=str,
        default=None,
        help="Optional initial prompt / vocabulary hint for Whisper transcription (speaker names, slang, domain terms)",
    )
    parser.add_argument("--ai-backend", choices=["manual", "gemini", "g4f", "local", "custom", "offline"], help="AI backend for viral analysis")
    parser.add_argument("--ai-base-url", help="Base URL for custom OpenAI-compatible API (e.g. 'http://localhost:11434/v1')")
    parser.add_argument("--api-key", help="API Key (required for Gemini or custom cloud AI)")
    
    parser.add_argument("--chunk-size", help="Override Chunk Size")
    parser.add_argument("--ai-model-name", help="Override AI Model Name")

    parser.add_argument("--project-path", help="Path to existing project folder (overrides URL/Latest)")
    parser.add_argument("--workflow", choices=["1", "2", "3"], default="1", help="Workflow choice: 1=Full, 2=Cut Only, 3=Subtitles Only")
    parser.add_argument(
        "--orientation",
        choices=["9:16", "16:9", "1:1", "9:16_gaming_split"],
        default="9:16",
        help="Target video orientation / framing format"
    )
    parser.add_argument(
        "--pipeline-mode",
        choices=["podcast", "gaming"],
        default="podcast",
        help="Moment detection pipeline: 'podcast' (narrative LLM) or 'gaming' (offline multimodal audio/face/keyword)",
    )
    parser.add_argument(
        "--gaming-facecam",
        type=str,
        default="auto",
        help="Normalized x,y,w,h crop coordinates or preset quadrant (top-right, top-left, bottom-left, bottom-right, auto) for facecam in 9:16 gaming split mode"
    )
    parser.add_argument(
        "--gaming-gameplay",
        type=str,
        default="0.25,0.0,0.50,0.622",
        help="Normalized x,y,w,h crop coordinates for gameplay in 9:16 gaming split mode"
    )
    parser.add_argument(
        "--gaming-layout",
        type=str,
        default="split_30_70",
        choices=["split_30_70", "split_40_60", "floating_pip", "blurred_bg"],
        help="Gaming layout preset: split_30_70, split_40_60, floating_pip, blurred_bg"
    )
    parser.add_argument(
        "--gaming-killfeed",
        type=str,
        default=None,
        help="Normalized x,y,w,h crop coordinates for killfeed overlay in gaming split mode"
    )
    parser.add_argument(
        "--manual-crop",
        type=str,
        default=None,
        help="Normalized x,y,w,h crop coordinates for manual 9:16 vertical crop"
    )
    parser.add_argument(
        "--max-render-workers",
        type=int,
        default=None,
        help="Maximum concurrent worker threads for clip layout rendering and subtitle burning (defaults to VIRALCUTTER_MAX_RENDER_WORKERS or safe cap)"
    )
    parser.add_argument("--face-model", choices=["insightface", "mediapipe"], default="insightface", help="Face detection model")
    parser.add_argument("--face-mode", choices=["auto", "1", "2", "none"], default="auto", help="Face tracking mode: auto, 1, 2, none")
    parser.add_argument("--subtitle-config", help="Path to subtitle configuration JSON file")
    parser.add_argument("--no-face-mode", choices=["padding", "zoom"], default="padding", help="Method to handle segments with no face detected: 'padding' (9:16 frame with black bars) or 'zoom' (Center Crop Zoom)")
    parser.add_argument("--face-detect-interval", type=str, default="0.17,1.0", help="Face detection interval in seconds. Single value or 'interval_1face,interval_2face'")
    parser.add_argument("--face-filter-threshold", type=float, default=0.35, help="Relative area threshold to ignore background faces (default: 0.35)")
    parser.add_argument("--face-two-threshold", type=float, default=0.60, help="Relative area threshold to trigger 2-face mode (default: 0.60)")
    parser.add_argument("--face-confidence-threshold", type=float, default=0.30, help="Face detection confidence threshold (0.0 - 1.0) (default: 0.30)")
    parser.add_argument("--face-dead-zone", type=str, default="40", help="Camera movement dead zone in pixels (default: 40)") # str to support future "auto"
    parser.add_argument("--camera-transition", choices=["smooth", "hard_cut"], default="smooth", help="Camera transition mode: 'smooth' or 'hard_cut'")
    parser.add_argument("--min-cut-hold", type=float, default=3.0, help="Minimum hold time in seconds between speaker cuts in hard_cut mode (default: 3.0)")
    parser.add_argument("--focus-active-speaker", action="store_true", help="Enable active speaker focus")
    parser.add_argument("--active-speaker-mar", type=float, default=0.03, help="Mouth Aspect Ratio threshold for active speaker (0.0 - 1.0) (default: 0.03)")
    parser.add_argument("--active-speaker-score-diff", type=float, default=1.5, help="Score difference to focus on active speaker (default: 1.5)")
    parser.add_argument("--include-motion", action="store_true", help="Include motion (body/head movement) in activity score")
    parser.add_argument("--active-speaker-motion-threshold", type=float, default=3.0, help="Motion deadzone in pixels (default: 3.0)")
    parser.add_argument("--active-speaker-motion-sensitivity", type=float, default=0.05, help="Motion sensitivity multiplier (default: 0.05)")
    parser.add_argument("--active-speaker-decay", type=float, default=2.0, help="Activity score decay rate (default: 2.0)")
    parser.add_argument("--skip-prompts", action="store_true", help="Skip interactive prompts and use defaults/existing files")
    parser.add_argument("--transcribe-only", action="store_true", help="Stop cleanly after WhisperX transcription")
    parser.add_argument("--use-existing-segments", action="store_true", help="Reuse existing viral_segments.txt or viral_segments.json across all pipeline modes")
    parser.add_argument("--force-recut", action="store_true", help="Force re-cutting segments even if cuts/ already exists")
    parser.add_argument("--video-quality", choices=["best", "1080p", "720p", "480p"], default="best", help="Video download quality")
    parser.add_argument("--skip-youtube-subs", action="store_true", help="Skip downloading YouTube subtitles")
    parser.add_argument("--translate-target", help="Target language code for subtitle translation (e.g. 'pt', 'en').")
    parser.add_argument("--enable-hook-header", "--enable_hook_header", dest="enable_hook_header", action=argparse.BooleanOptionalAction, default=True, help="Enable AI Hook Title Overlay (Stop-the-Scroll Header)")
    parser.add_argument("--hook-header-style", "--hook_header_style", dest="hook_header_style", default="yellow_box", choices=["yellow_box", "white_box", "neon"], help="Style preset for AI Hook Header")
    parser.add_argument("--smart-clipping", action="store_true", help="Enable Automated Smart-Clipping")
    parser.add_argument("--smart-clipping-mode", choices=["splice", "continuous"], default="splice", help="Smart-clipping mode: 'splice' (Hook+Core+Payoff) or 'continuous'")
    parser.add_argument("--smart-snap-margin", type=float, default=0.05, help="Word snapping safety margin in seconds (default: 0.05)")
    parser.add_argument("--smart-remove-dead-air", action="store_true", help="Auto jump-cut awkward silence between words")
    parser.add_argument("--smart-silence-threshold", type=float, default=0.6, help="Silence threshold in seconds to trigger jump-cut (default: 0.6)")
    parser.add_argument("--smart-target-pause", type=float, default=0.18, help="Target residual pause duration in seconds when compressing dead air (default: 0.18)")
    parser.add_argument("--smart-audio-energy-guard", action=argparse.BooleanOptionalAction, default=True, help="Preserve pauses containing audible non-speech audio such as laughter or sighs")
    parser.add_argument("--smart-audio-fade-ms", type=float, default=20.0, help="Micro audio fade duration in ms at splice boundaries (default: 20.0, 0 disables)")
    parser.add_argument("--smart-punch-in-zoom", action="store_true", help="Apply subtle alternating punch-in zoom on odd spliced sub-segments")
    parser.add_argument("--smart-j-cut", type=float, default=0.0, help="Subtle J-cut audio pre-roll duration in seconds across splice boundaries (default: 0.0)")
    parser.add_argument("--smart-l-cut", type=float, default=0.0, help="Subtle L-cut audio carry-over duration in seconds across splice boundaries (default: 0.0)")
    parser.add_argument(
        "--watermark-mode",
        choices=[
            "disabled",
            "image",
            "text",
        ],
        default="disabled",
        help="Watermark mode",
    )
    parser.add_argument(
        "--watermark-image",
        help="Path to the image logo used as watermark",
    )
    parser.add_argument(
        "--watermark-text",
        default="",
        help="Text used for a text watermark",
    )
    parser.add_argument(
        "--watermark-text-color",
        default="#FFFFFF",
        help="Text watermark color",
    )
    parser.add_argument(
        "--watermark-background-color",
        default="#000000",
        help="Text watermark background color",
    )
    parser.add_argument(
        "--watermark-background-opacity",
        type=float,
        default=0.35,
        help=(
            "Text watermark background opacity "
            "from 0.0 to 1.0"
        ),
    )
    parser.add_argument(
        "--watermark-font-size",
        type=int,
        default=48,
        help="Text watermark font size in pixels",
    )
    parser.add_argument(
        "--watermark-position",
        choices=[
            "top_left",
            "top_center",
            "top_right",
            "center",
            "bottom_left",
            "bottom_center",
            "bottom_right",
            "custom",
        ],
        default="top_right",
        help="Watermark position",
    )
    parser.add_argument(
        "--watermark-scale",
        type=float,
        default=12.0,
        help=(
            "Maximum watermark width as "
            "percentage of video width"
        ),
    )
    parser.add_argument(
        "--watermark-opacity",
        type=float,
        default=0.85,
        help="Watermark opacity from 0.0 to 1.0",
    )
    parser.add_argument(
        "--watermark-h-margin",
        type=int,
        default=40,
        help="Horizontal watermark margin in pixels",
    )
    parser.add_argument(
        "--watermark-v-margin",
        type=int,
        default=40,
        help="Vertical watermark margin in pixels",
    )
    parser.add_argument(
        "--watermark-custom-x",
        type=int,
        default=40,
        help="Custom watermark X position in pixels",
    )
    parser.add_argument(
        "--watermark-custom-y",
        type=int,
        default=40,
        help="Custom watermark Y position in pixels",
    )
    parser.add_argument(
        "--watermark-start",
        type=float,
        default=0.0,
        help="Watermark start time in seconds",
    )
    parser.add_argument(
        "--watermark-end",
        type=float,
        default=0.0,
        help=(
            "Watermark end time in seconds; "
            "0 means video end"
        ),
    )
    parser.add_argument(
        "--watermark-fade-in",
        type=float,
        default=0.5,
        help="Watermark fade-in duration in seconds",
    )
    parser.add_argument(
        "--watermark-fade-out",
        type=float,
        default=0.5,
        help="Watermark fade-out duration in seconds",
    )
    parser.add_argument(
        "--enable-html-broll",
        action="store_true",
        default=False,
        help="Enable contextual HTML motion graphic B-roll overlays",
    )
    parser.add_argument(
        "--enable-broll-sfx",
        action="store_true",
        default=True,
        help="Enable tactile paper and marker sound effects for HTML B-roll",
    )
    parser.add_argument(
        "--no-broll-sfx",
        dest="enable_broll_sfx",
        action="store_false",
        help="Disable sound effects for HTML B-roll",
    )
    parser.add_argument(
        "--broll-sfx-volume",
        type=float,
        default=0.35,
        help="Volume multiplier for B-roll sound effects (0.0 to 1.0, default: 0.35)",
    )

    return parser


def parse_arguments(argv=None):
    return build_parser().parse_args(argv)


def main():
    args = parse_arguments()
    if getattr(args, "transcribe_only", False):
        args.skip_prompts = True
    
    # Workflow Logic
    workflow_choice = args.workflow
    
    # If Subtitles Only, checking project path
    if workflow_choice == "3" and not args.project_path and not args.url and not args.gdrive_url and not args.gdrive_file_id and not args.skip_prompts:
        # Prompt for project path or use latest if not provided?
        pass # Will handle in main flow

    # Modo Apenas Queimar Legenda (Legacy support, mapped to Workflow 3 internally if burn-only is set)
    # Verifica o argumento CLI ou uma variável local hardcoded (para compatibilidade)
    burn_only_mode = args.burn_only

    if burn_only_mode:
        print(i18n("Burn only mode activated. Switching to Workflow 3..."))
        workflow_choice = "3"

    # Obtenção de Inputs (CLI ou Interativo)
    if args.gdrive_file_id and (args.gdrive_url or args.url):
        print(i18n("Warning: Google Drive file selection provided. Ignoring URL inputs."))
    elif args.gdrive_url and args.url:
        print(i18n("Warning: Both --url and --gdrive-url provided. Using --gdrive-url."))

    url = args.gdrive_url or args.url
    is_gdrive = bool(args.gdrive_url)
    project_path_arg = args.project_path
    input_video = None

    # Se project_path for fornecido, ignoramos URL
    if project_path_arg:
        if os.path.exists(project_path_arg):
             print(i18n("Using provided project path: {}").format(project_path_arg))
             # Tentar achar o input.mp4 pra manter compatibilidade de variaveis, embora Workflow 3 não precise de download
             possible_input = os.path.join(project_path_arg, "input.mp4")
             if os.path.exists(possible_input):
                 input_video = possible_input
             else:
                 # Se não tiver input.mp4, tudo bem para workflow 3, mas definimos um dummy para não quebrar logica
                 input_video = os.path.join(project_path_arg, "dummy_input.mp4")
             
             # Se for workflow 3, não precisamos de URL
        else:
             print(i18n("Error: Provided project path does not exist."))
             sys.exit(1)

    # Se não temos URL via CLI nem Project Path, pedimos agora
    if not url and not project_path_arg and not args.gdrive_file_id:
        if args.skip_prompts:
             print(i18n("No URL provided and skipping prompts. Trying to load latest project..."))
             # Fallthrough to project loading logic
        else:
            user_input = input(i18n("Enter the YouTube video URL (or press Enter to use latest project): ")).strip()
            if user_input:
                url = user_input
    
    if not url and not input_video and not args.gdrive_file_id:
        # Usuário apertou Enter (Vazio) -> Tentar pegar último projeto
        base_virals = os.environ.get("VIRALCUTTER_OUTPUT_DIR", "").strip() or "VIRALS"
        if os.path.exists(base_virals):
            subdirs = [os.path.join(base_virals, d) for d in os.listdir(base_virals) if os.path.isdir(os.path.join(base_virals, d))]
            if subdirs:
                latest_project = max(subdirs, key=os.path.getmtime)
                detected_video = os.path.join(latest_project, "input.mp4")
                if os.path.exists(detected_video):
                    input_video = detected_video
                    print(i18n("Using latest project: {}").format(latest_project))
                else:
                    print(i18n("Latest project found but 'input.mp4' is missing."))
                    sys.exit(1)
            else:
                print(i18n("No existing projects found in VIRALS folder."))
                sys.exit(1)
        else:
             print(i18n("VIRALS folder not found. Cannot load latest project."))
             sys.exit(1)

    # -------------------------------------------------------------------------
    # Checagem Antecipada de Segmentos Virais (Para pular configurações se já existirem)
    # -------------------------------------------------------------------------
    viral_segments = None
    project_folder_anticipated = None
    num_segments = None
    viral_mode = False
    themes = ""
    ai_backend = "manual" # default
    api_key = None

    if not getattr(args, "transcribe_only", False):
        if input_video:
            # Se já temos o vídeo, podemos deduzir a pasta
            project_folder_anticipated = os.path.dirname(input_video)
            viral_segments_file = os.path.join(project_folder_anticipated, "viral_segments.txt")
            use_existing_flag = getattr(args, "use_existing_segments", False)
            manual_skip_flag = (
                getattr(args, "ai_backend", None) == "manual"
                and getattr(args, "skip_prompts", False)
            )
            legacy_flag = (
                os.path.exists(viral_segments_file)
                and not getattr(args, "smart_clipping", False)
                and getattr(args, "pipeline_mode", "podcast") != "gaming"
            )

            if use_existing_flag:
                loaded_segs, loaded_path = _load_existing_viral_segments(project_folder_anticipated)
                if loaded_segs and loaded_segs.get("segments"):
                    viral_segments = loaded_segs
                    print(i18n("Loaded existing viral segments from {}. Skipping configuration prompts.").format(loaded_path))
                elif workflow_choice != "3" and not burn_only_mode:
                    print(i18n("Error: --use-existing-segments specified, but no valid segments found in {}.").format(project_folder_anticipated), flush=True)
                    sys.exit(1)
            elif manual_skip_flag:
                loaded_segs, loaded_path = _load_existing_viral_segments(project_folder_anticipated)
                if loaded_segs and loaded_segs.get("segments"):
                    viral_segments = loaded_segs
                    print(i18n("Loaded existing viral segments from {}. Skipping configuration prompts.").format(loaded_path))
            elif legacy_flag:
                print(i18n("\nExisting viral segments found: {}").format(viral_segments_file))
                if args.skip_prompts:
                    use_existing_json = 'yes'
                else:
                    use_existing_json = input(i18n("Use existing viral segments? (yes/no) [default: yes]: ")).strip().lower()

                if use_existing_json in ['', 'y', 'yes']:
                    try:
                        with open(viral_segments_file, 'r', encoding='utf-8') as f:
                            viral_segments = json.load(f)
                        print(i18n("Loaded existing viral segments. Skipping configuration prompts."))
                        if viral_segments and "segments" in viral_segments:
                            print(f"DEBUG: Loaded {len(viral_segments['segments'])} segments from file.")
                        else:
                            print("DEBUG: Loaded JSON but 'segments' key is missing or empty.")
                    except Exception as e:
                        print(i18n("Error loading JSON: {}.").format(e))

        if not viral_segments:
            num_segments = args.segments
            if not num_segments:
                if args.skip_prompts:
                    print(i18n("No segments count provided and skip-prompts is ON. Using default 3."))
                    num_segments = 3
                else:
                    num_segments = interactive_input_int("Enter the number of viral segments to create: ")

            viral_mode = args.viral
            if not args.viral and not args.themes:
                if args.skip_prompts:
                    print(i18n("Viral mode not set, defaulting to True."))
                    viral_mode = True
                else:
                    response = input(i18n("Do you want viral mode? (yes/no): ")).lower()
                    viral_mode = response in ['yes', 'y']
            
            themes = args.themes if args.themes else ""
            if not viral_mode and not themes:
                if not args.skip_prompts:
                     themes = input(i18n("Enter themes (comma-separated, leave blank if viral mode is True): "))

            # Duration Config
            print(i18n("\nCurrent duration settings: {}s - {}s").format(args.min_duration, args.max_duration))
            if not args.skip_prompts:
                change_dur = input(i18n("Change duration? (y/n) [default: n]: ")).strip().lower()
                if change_dur in ['y', 'yes']:
                     try:
                         min_d = input(i18n("Minimum duration [{}]: ").format(args.min_duration)).strip()
                         if min_d: args.min_duration = int(min_d)
                         
                         max_d = input(i18n("Maximum duration [{}]: ").format(args.max_duration)).strip()
                         if max_d: args.max_duration = int(max_d)
                     except ValueError:
                         print(i18n("Invalid number. Using previous values."))

            # Load API Config
            config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'api_config.json')
            api_config = {}
            if os.path.exists(config_path):
                try:
                    with open(config_path, 'r', encoding='utf-8') as f:
                        api_config = json.load(f)
                except:
                    pass

            # Seleção do Backend de IA
            ai_backend = args.ai_backend
            
            # Try to load backend from config if not in args
            if not ai_backend and api_config.get("selected_api"):
                ai_backend = api_config.get("selected_api")
                print(i18n("Using AI Backend from config: {}").format(ai_backend))

            is_gaming_pipeline = (getattr(args, "pipeline_mode", "podcast") == "gaming")
            if is_gaming_pipeline and not ai_backend:
                ai_backend = "offline"
            elif not ai_backend:
                if args.skip_prompts:
                    print(i18n("No AI backend selected, defaulting to Manual."))
                    ai_backend = "manual"
                else:
                    if args.skip_prompts:
                        print(i18n("No AI backend selected, defaulting to Manual."))
                        ai_backend = "manual"
                    else:
                        print("\n" + i18n("Select AI Backend for Viral Analysis:"))
                        print(i18n("1. Gemini API (Best / Recommended)"))
                        print(i18n("2. G4F (Free / Experimental)"))
                        print(i18n("3. Local (GGUF via llama.cpp)"))
                        print(i18n("4. Manual (Copy/Paste Prompt)"))
                        choice = input(i18n("Choose (1-4): ")).strip()
                        
                        if choice == "1":
                            ai_backend = "gemini"
                        elif choice == "2":
                            ai_backend = "g4f"
                        elif choice == "3":
                            ai_backend = "local"
                            # Interactive model selection for local
                            # List models
                            models_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models")
                            if not os.path.exists(models_dir): os.makedirs(models_dir)
                            models = [f for f in os.listdir(models_dir) if f.endswith(".gguf")]
                            
                            if not models:
                                print(i18n("\nNo .gguf models found in 'models' directory."))
                                print(i18n("Please place a module file in: {}").format(models_dir))
                                print(i18n("Falling back to Manual..."))
                                ai_backend = "manual"
                            else:
                                print(i18n("\nAvailable Models:"))
                                for idx, m in enumerate(models):
                                    print(f"{idx+1}. {m}")
                                
                                try:
                                    m_idx = int(input(i18n("Select Model (Number): "))) - 1
                                    if 0 <= m_idx < len(models):
                                        args.ai_model_name = models[m_idx] # Set global arg
                                    else:
                                        print(i18n("Invalid selection. Using first model."))
                                        args.ai_model_name = models[0]
                                except:
                                     print(i18n("Invalid input. Using first model."))
                                     args.ai_model_name = models[0]
                                     
                        else:
                            ai_backend = "manual"

            api_key = args.api_key
            # Check config for API Key if using Gemini
            if ai_backend == "gemini" and not api_key:
                cfg_key = api_config.get("gemini", {}).get("api_key", "")
                if cfg_key and cfg_key != "SUA_KEY_AQUI":
                    api_key = cfg_key
            
            if ai_backend == "gemini" and not api_key:
                if args.skip_prompts:
                    print(i18n("Gemini API key missing, but skip-prompts is ON. Might fail."))
                else:
                    print(i18n("Gemini API Key not found in api_config.json or arguments."))
                    api_key = input(i18n("Enter your Gemini API Key: ")).strip()
    # Workflow & Face Config Inputs
    workflow_choice = "3" if burn_only_mode else args.workflow
    face_model = args.face_model
    face_mode = args.face_mode
    if getattr(args, "pipeline_mode", "podcast") == "gaming" and args.orientation == "9:16":
        args.orientation = "9:16_gaming_split"
        face_mode = "none"
    if args.orientation == "9:16_gaming_split" or args.manual_crop:
        face_mode = "none"

    # If args weren't provided and we are not skipping prompts, ask user
    # Note: argparse defaults are set, so they "are provided" effectively.
    # To truly detect "not provided", request default=None in argparse. 
    # But for "Simplified Mode", defaults are good.
    # Advanced users use params.
    # We will assume CLI defaults are what we want if skip_prompts is on.
    
    # Logic for detection intervals (Moved out of interactive block to support CLI/WebUI)
    detection_intervals = None
    if args.face_detect_interval:
        try:
            parts = args.face_detect_interval.split(',')
            if len(parts) == 1:
                val = float(parts[0])
                detection_intervals = {'1': val, '2': val}
            elif len(parts) >= 2:
                val1 = float(parts[0])
                val2 = float(parts[1])
                detection_intervals = {'1': val1, '2': val2}
        except ValueError:
            pass

    if not args.burn_only and not args.skip_prompts:
        # Interactive Face Config
        print(i18n("\n--- Face Detection Settings ---"))
        print(i18n("Current Face Model: {} | Mode: {}").format(face_model, face_mode))
        
        if detection_intervals:
             print(i18n("Custom detection intervals: {}").format(detection_intervals))
        else:
             print(i18n("Using dynamic intervals: 1s for 2-face, ~0.16s for 1-face."))


    # Pipeline Execution
    try:
        # 1. Download & Project Setup
        print(f"DEBUG: Checking input_video state. input_video={input_video}")
        
        if not input_video:
            if not url and not args.gdrive_file_id:
                print(i18n("Error: No URL or Google Drive video selected and no existing video selected."))
                sys.exit(1)
                
            print(i18n("Starting download..."), flush=True)
            output_root = os.environ.get("VIRALCUTTER_OUTPUT_DIR", "").strip() or "VIRALS"
            if args.gdrive_file_id:
                download_result = download_video.download_from_gdrive_file_id(
                    args.gdrive_file_id,
                    file_name=args.gdrive_file_name,
                    base_root=output_root,
                )
            elif is_gdrive:
                download_result = download_video.download_from_gdrive(url, base_root=output_root)
            else:
                download_subs = not args.skip_youtube_subs
                download_result = download_video.download(
                    url,
                    base_root=output_root,
                    download_subs=download_subs,
                    quality=args.video_quality,
                )
            
            if isinstance(download_result, tuple):
                input_video, project_folder = download_result
            else:
                input_video = download_result
                project_folder = os.path.dirname(input_video)
                
            print(f"DEBUG: Download finished. input_video={input_video}, project_folder={project_folder}")
            
        else:
            # Reuso de video existente
            print("DEBUG: Using existing video logic.")
            project_folder = os.path.dirname(input_video)
            
        print(f"Project Folder: {project_folder}", flush=True)

        watermark_config = watermark.build_config(
            mode=args.watermark_mode,
            image_path=args.watermark_image,
            text=args.watermark_text,
            text_color=args.watermark_text_color,
            background_color=(
                args.watermark_background_color
            ),
            background_opacity=(
                args.watermark_background_opacity
            ),
            font_size=args.watermark_font_size,
            position=args.watermark_position,
            scale_percent=args.watermark_scale,
            opacity=args.watermark_opacity,
            h_margin=args.watermark_h_margin,
            v_margin=args.watermark_v_margin,
            custom_x=args.watermark_custom_x,
            custom_y=args.watermark_custom_y,
            start_time=args.watermark_start,
            end_time=args.watermark_end,
            fade_in=args.watermark_fade_in,
            fade_out=args.watermark_fade_out,
        )

        if (
            workflow_choice != "2"
            and watermark_config["mode"] == "image"
        ):
            watermark_config["image_path"] = (
                watermark.persist_image_asset(
                    watermark_config["image_path"],
                    project_folder,
                )
            )

        # 2. Transcribe
        target_video_for_audio = input_video
        if (not target_video_for_audio or not os.path.exists(target_video_for_audio)) and project_folder:
            cand = os.path.join(project_folder, "input.mp4")
            if os.path.exists(cand):
                target_video_for_audio = cand
        cached_audio = extract_cached_audio(target_video_for_audio, project_folder)

        if workflow_choice == "3":
            print(i18n("Workflow 3: Skipping Transcribe."))
            # We assume transcription exists (SRT/JSON) or we won't need it for 'adjust_subtitles' if it uses 'subs/*.json' which are created by 'cut_segments'
            # Actually 'adjust_subtitles' reads from 'project_folder/subs'.
            # viral_segments = True # Removed to avoid overwritting dict loaded earlier
        else:
            print(i18n("Transcribing with model {}...").format(args.model), flush=True)
            # Se skip config, args.model é default
            srt_file, tsv_file = transcribe_video.transcribe(
                input_video,
                args.model,
                project_folder=project_folder,
                language=args.language,
                batch_size=args.whisper_batch_size,
                chunk_size=args.whisper_chunk_size,
                preset_name=args.whisper_preset,
                audio_path=cached_audio,
                initial_prompt=args.whisper_prompt,
            )

        if getattr(args, "transcribe_only", False):
            print(i18n("Process completed! Check your results in: {}").format(project_folder), flush=True)
            sys.exit(0)
 
        # 3. Create Viral Segments
        if workflow_choice != "3":
            # Se não carregamos 'viral_segments' lá em cima (ou se era download novo), checamos agora ou criamos
            if not viral_segments:
                use_existing_flag = getattr(args, "use_existing_segments", False)
                manual_skip_flag = (
                    getattr(args, "ai_backend", None) == "manual"
                    and getattr(args, "skip_prompts", False)
                )
                viral_segments_file_late = os.path.join(project_folder, "viral_segments.txt")
                legacy_flag = (
                    os.path.exists(viral_segments_file_late)
                    and not getattr(args, "smart_clipping", False)
                    and getattr(args, "pipeline_mode", "podcast") != "gaming"
                )
                if use_existing_flag:
                    loaded_segs, loaded_path = _load_existing_viral_segments(project_folder)
                    if not loaded_segs or not loaded_segs.get("segments"):
                        print(i18n("Error: --use-existing-segments specified, but no valid segments found in {}.").format(project_folder), flush=True)
                        sys.exit(1)
                    viral_segments = loaded_segs
                    print(i18n("Loaded existing viral segments from {}.").format(loaded_path))
                elif manual_skip_flag:
                    loaded_segs, loaded_path = _load_existing_viral_segments(project_folder)
                    if loaded_segs and loaded_segs.get("segments"):
                        viral_segments = loaded_segs
                        print(i18n("Loaded existing viral segments from {}.").format(loaded_path))
                elif legacy_flag:
                    print(i18n("Found existing viral segments file at {}").format(viral_segments_file_late))
                    if args.skip_prompts:
                        print(i18n("Skipping prompts enabled. Loading existing segments."))
                        try:
                            with open(viral_segments_file_late, 'r', encoding='utf-8') as f:
                                viral_segments = json.load(f)
                        except Exception as e:
                            print(i18n("Error loading existing JSON: {}. Proceeding to create new segments.").format(e))
                    else:
                        print(i18n("Loading existing viral segments found at {}").format(viral_segments_file_late))
                        try:
                            with open(viral_segments_file_late, 'r', encoding='utf-8') as f:
                                viral_segments = json.load(f)
                        except Exception as e:
                            print(i18n("Error loading existing JSON: {}.").format(e))
                    
                if not viral_segments:
                    if args.pipeline_mode == "gaming":
                        print(i18n("Running Offline Multimodal Gaming Moment Detection Pipeline..."))
                        from scripts import gaming_scorer
                        args.smart_remove_dead_air = False

                        input_json_path = os.path.join(project_folder, "input.json")
                        transcript_data = {}
                        if os.path.exists(input_json_path):
                            try:
                                with open(input_json_path, "r", encoding="utf-8") as f:
                                    transcript_data = json.load(f)
                            except Exception:
                                pass
                        if not transcript_data:
                            try:
                                transcript_data = create_viral_segments.load_transcript(project_folder)
                            except Exception:
                                transcript_data = {}

                        words = smart_clipping.extract_words_from_transcript(transcript_data)

                        video_file = input_video
                        if not video_file or not os.path.exists(video_file):
                            cand = os.path.join(project_folder, "input.mp4")
                            if os.path.exists(cand):
                                video_file = cand

                        video_duration = 0.0
                        try:
                            video_duration = transcribe_video.get_audio_duration(video_file) or 0.0
                        except Exception:
                            pass
                        if not video_duration:
                            try:
                                video_duration = refine_segments.get_project_video_duration(project_folder) or 0.0
                            except Exception:
                                pass
                        if not video_duration and words:
                            video_duration = max(w.get("end", 0.0) for w in words)

                        resolved_lang = transcript_data.get("language") or args.language
                        facecam_crop = args.gaming_facecam
                        if (facecam_crop == "auto" or not facecam_crop) and video_file:
                            facecam_crop = gaming_facecam_detector.auto_detect_facecam_box(video_file)
                            args.gaming_facecam = facecam_crop
                        viral_segments = gaming_scorer.run_gaming_clipping_pipeline(
                            video_path=video_file,
                            project_folder=project_folder,
                            transcript_words=words,
                            video_duration=video_duration,
                            num_segments=num_segments,
                            min_duration=args.min_duration,
                            max_duration=args.max_duration,
                            facecam_crop=facecam_crop,
                            language=resolved_lang,
                            ai_backend=ai_backend,
                            api_key=api_key,
                            ai_model_name=getattr(args, "ai_model_name", None),
                            base_url=getattr(args, "ai_base_url", None),
                            audio_path=cached_audio,
                        )
                    elif args.smart_clipping:
                        print(i18n("Running Automated Smart-Clipping (Mode: {})...").format(args.smart_clipping_mode))
                        viral_segments = smart_clipping.run_smart_clipping_pipeline(
                            project_folder=project_folder,
                            min_duration=args.min_duration,
                            max_duration=args.max_duration,
                            mode=args.smart_clipping_mode,
                            snap_margin=args.smart_snap_margin,
                            ai_backend=ai_backend,
                            api_key=api_key,
                            ai_model_name=args.ai_model_name,
                            base_url=args.ai_base_url,
                            remove_dead_air=args.smart_remove_dead_air,
                            silence_threshold=args.smart_silence_threshold,
                            num_segments=num_segments,
                            chunk_size_arg=args.chunk_size,
                            prompt_file_arg=args.prompt_file,
                            viral_mode=viral_mode,
                            themes=themes,
                            target_pause=args.smart_target_pause,
                            audio_energy_guard=args.smart_audio_energy_guard,
                            audio_path=cached_audio,
                            audio_fade_ms=args.smart_audio_fade_ms,
                            punch_in_zoom=args.smart_punch_in_zoom,
                            j_cut_sec=args.smart_j_cut,
                            l_cut_sec=args.smart_l_cut,
                        )
                    else:
                        print(i18n("Creating viral segments using {}...").format(ai_backend.upper()), flush=True)
                        viral_segments = create_viral_segments.create(
                            num_segments,
                            viral_mode,
                            themes,
                            args.min_duration,
                            args.max_duration,
                            ai_mode=ai_backend,
                            api_key=api_key,
                            project_folder=project_folder,
                            chunk_size_arg=args.chunk_size,
                            model_name_arg=args.ai_model_name,
                            prompt_file_arg=args.prompt_file,
                            base_url_arg=args.ai_base_url,
                        )
                if not viral_segments or not viral_segments.get("segments"):
                    print(i18n("Error: No viral segments were generated."))
                    print(i18n("Possible reasons: API error, Model not found, or empty response."))
                    print(i18n("Stopping execution."))
                    sys.exit(1)
                
                save_json.save_viral_segments(viral_segments, project_folder=project_folder) 

        # 3.5. Fix Raw Segments (missing timestamps)
        if workflow_choice != "3" and viral_segments and "segments" in viral_segments:
            segs = viral_segments.get("segments", [])
            if segs and len(segs) > 0:
                 # Check first segment for duration 0 but having start_time_ref or just check duration
                 first = segs[0]
                 # If duration is effectively 0 and we have a ref tag (or even if we dont, we cant cut 0s video)
                 # We assume if duration is 0, it is raw.
                 if first.get("duration", 0) == 0:
                      print(i18n("Detected raw AI segments without timestamps (Duration 0). Running alignment..."))
                      try:
                          # Load transcript
                          transcript = create_viral_segments.load_transcript(project_folder)
                          # Process (Align)
                          # Use None for output_count to keep all found segments
                          viral_segments = create_viral_segments.process_segments(
                              segs, 
                              transcript, 
                              args.min_duration, 
                              args.max_duration, 
                              output_count=None 
                          )
                          save_json.save_viral_segments(viral_segments, project_folder=project_folder)
                          print(i18n("Segments aligned and saved."))
                      except Exception as e:
                          print(i18n("Failed to align raw segments: {}").format(e))
                          # If alignment fails, it might crash later, but we tried. 

        # 3.6. Snap segment timing to sentence boundaries before cutting
        segs_for_refine = viral_segments.get("segments", []) if viral_segments else []
        has_pre_refined = any(
            isinstance(s, dict) and (
                bool(s.get("segments_to_splice"))
                or bool(s.get("sub_segments"))
                or bool(s.get("pre_refined"))
                or bool(s.get("sentence_snapped"))
                or bool(s.get("roll_padded"))
            )
            for s in segs_for_refine
        )
        if (
            workflow_choice != "3"
            and getattr(args, "pipeline_mode", "podcast") != "gaming"
            and not getattr(args, "smart_clipping", False)
            and not has_pre_refined
            and viral_segments
            and "segments" in viral_segments
        ):
            try:
                viral_segments = refine_segments.refine_to_sentence_boundaries(
                    viral_segments,
                    project_folder=project_folder,
                    min_duration=args.min_duration,
                    max_duration=args.max_duration,
                    snap_window=4.0,
                    pre_roll=args.pre_roll,
                    post_roll=args.post_roll,
                )

                save_json.save_viral_segments(viral_segments, project_folder=project_folder)

                print(i18n("Segment timings snapped to sentence boundaries."))
            except Exception as e:
                print(i18n("Warning: sentence boundary snap skipped: {}").format(e))

        # 4. Cut Segments
        # Se workflow for 3, pulamos corte
        if workflow_choice == "3":
            print(i18n("Workflow 3 (Subtitles Only): Skipping Cut and Edit."))
            # Deduzir cuts folder apenas para log
            cuts_folder = os.path.join(project_folder, "cuts")
        else:
            cuts_folder = os.path.join(project_folder, "cuts")
            skip_cutting = False
            
            if os.path.exists(cuts_folder) and os.listdir(cuts_folder):
                print(i18n("\nExisting cuts found in: {}").format(cuts_folder))
                seg_mtimes = [
                    os.path.getmtime(os.path.join(project_folder, fname))
                    for fname in ("viral_segments.txt", "viral_segments.json")
                    if os.path.isfile(os.path.join(project_folder, fname))
                ]
                cut_mtimes = [
                    os.path.getmtime(os.path.join(cuts_folder, f))
                    for f in os.listdir(cuts_folder)
                    if os.path.isfile(os.path.join(cuts_folder, f))
                ]
                segments_newer_than_cuts = bool(
                    seg_mtimes and cut_mtimes and max(seg_mtimes) > min(cut_mtimes)
                )

                if getattr(args, "force_recut", False):
                    print(i18n("Force re-cut enabled; regenerating cuts..."))
                    cut_again_resp = "yes"
                elif segments_newer_than_cuts:
                    print(i18n("Viral segments updated since last cut; regenerating cuts..."))
                    cut_again_resp = "yes"
                elif args.skip_prompts:
                    cut_again_resp = 'no'
                else:
                    cut_again_resp = input(i18n("Cuts already exist. Cut again? (yes/no) [default: no]: ")).strip().lower()
                
                # Default is no (skip) if they just press enter or say no
                if cut_again_resp not in ['y', 'yes']:
                    skip_cutting = True
            
            if skip_cutting:
                print(i18n("Skipping Video Rendering (using existing cuts), but updating Subtitle JSONs..."), flush=True)
            else:
                print(i18n("Cutting segments..."), flush=True)

            cut_segments.cut(
                viral_segments,
                project_folder=project_folder,
                skip_video=skip_cutting,
                audio_fade_ms=args.smart_audio_fade_ms,
                punch_in_zoom=args.smart_punch_in_zoom,
                j_cut_sec=args.smart_j_cut,
                l_cut_sec=args.smart_l_cut,
            )
        
        # 5. Workflow Check
        if workflow_choice == "2":
            print(i18n("Cut Only selected. Skipping Face Crop and Subtitles."), flush=True)
            print(i18n(f"Process completed! Check your results in: {project_folder}"), flush=True)
            sys.exit(0)

        # Check if source video is already vertical (e.g. 9:16)
        from scripts.gaming_split import is_vertical_video
        video_to_probe = input_video
        if not video_to_probe or not os.path.exists(video_to_probe):
            cand = os.path.join(project_folder, "input.mp4")
            if os.path.exists(cand):
                video_to_probe = cand
            else:
                cuts_folder = os.path.join(project_folder, "cuts")
                if os.path.exists(cuts_folder):
                    c_files = [
                        os.path.join(cuts_folder, f)
                        for f in sorted(os.listdir(cuts_folder))
                        if f.endswith(".mp4")
                    ]
                    if c_files:
                        video_to_probe = c_files[0]

        is_already_vertical = is_vertical_video(video_to_probe)

        if is_already_vertical and getattr(args, "pipeline_mode", "podcast") == "gaming":
            print(i18n("Source video is already vertical (portrait). Preserving original framing without gaming split..."))
            args.orientation = "16:9"  # Signals preserve_original_scale
            face_mode = "none"

        # 5. Edit Video / Preserve Original Framing
        subtitled_gaming_clips = set()
        if workflow_choice != "3":
            if (is_already_vertical and getattr(args, "pipeline_mode", "podcast") == "gaming"):
                print(i18n("Preserving original source framing..."), flush=True)
                preserve_segments.preserve_original_scale(project_folder=project_folder)
            elif args.orientation == "9:16_gaming_split":
                cuts_folder = os.path.join(project_folder, "cuts")
                cut_files = [
                    f for f in sorted(os.listdir(cuts_folder))
                    if f.endswith(".mp4") and "input" not in f.lower()
                ] if os.path.exists(cuts_folder) else []
                if cut_files and is_vertical_video(os.path.join(cuts_folder, cut_files[0])):
                    print(i18n("Source video is already vertical (portrait). Preserving original framing without gaming split..."))
                    print(i18n("Preserving original source framing..."), flush=True)
                    preserve_segments.preserve_original_scale(project_folder=project_folder)
                else:
                    print(i18n("Gaming Split framing mode selected (30% facecam top / 70% gameplay bottom)..."))
                    face_mode = "none"
                    from scripts import gaming_split
                    cuts_folder = os.path.join(project_folder, "cuts")
                    final_folder = os.path.join(project_folder, "final")
                    os.makedirs(final_folder, exist_ok=True)
                    face_modes = {}
                    cut_files = [
                        f for f in sorted(os.listdir(cuts_folder))
                        if f.endswith(".mp4") and "input" not in f.lower()
                    ] if os.path.exists(cuts_folder) else []
                    if getattr(args, "gaming_facecam", "auto") in ("auto", None, ""):
                        cand_video = locals().get("video_file") or input_video
                        source_vid = cand_video if cand_video and os.path.exists(cand_video) else (os.path.join(cuts_folder, cut_files[0]) if cut_files else None)
                        if source_vid:
                            args.gaming_facecam = gaming_facecam_detector.auto_detect_facecam_box(source_vid)

                    can_single_pass_subs = (
                        watermark_config.get("mode") == "disabled"
                        and not getattr(args, "enable_html_broll", False)
                    )
                    subs_dir = os.path.join(project_folder, "subs")
                    subs_ass_dir = os.path.join(project_folder, "subs_ass")
                    if can_single_pass_subs and os.path.exists(subs_dir):
                        sub_config_preview = get_subtitle_config(getattr(args, "subtitle_config", None))
                        layout_val = getattr(args, "gaming_layout", "split_30_70") or "9:16_gaming_split"
                        sub_config_preview["layout_mode"] = layout_val
                        if sub_config_preview.get("vertical_position") == 210:
                            layout_v_pos = {
                                "split_30_70": 400,
                                "split_40_60": 350,
                                "floating_pip": 120,
                                "blurred_bg": 180,
                            }
                            sub_config_preview["vertical_position"] = layout_v_pos.get(layout_val, 400)
                        if "enable_hook_header" not in sub_config_preview:
                            sub_config_preview["enable_hook_header"] = getattr(args, "enable_hook_header", True)
                        if "hook_header_style" not in sub_config_preview:
                            sub_config_preview["hook_header_style"] = getattr(args, "hook_header_style", "yellow_box")
                        if getattr(args, "translate_target", None) and args.translate_target.lower() != "none":
                            import asyncio
                            try:
                                asyncio.run(translate_json.translate_project_subs(project_folder, args.translate_target))
                            except Exception as e:
                                print(i18n("Translation failed: {}").format(e))
                        try:
                            adjust_subtitles.adjust(project_folder=project_folder, **sub_config_preview)
                        except Exception as e:
                            print(f"Pre-adjust subtitles skipped: {e}")

                    render_workers = getattr(args, "max_render_workers", None)
                    if render_workers is None or render_workers < 1:
                        render_workers = gaming_split.get_max_render_workers()
                    pool_workers = min(render_workers, len(cut_files)) if cut_files else 1

                    def _render_gaming_task(task_args):
                        idx, c_file = task_args
                        c_path = os.path.join(cuts_folder, c_file)
                        base_name = c_file.replace("_original_scale.mp4", "").replace(".mp4", "")
                        clean_clip_name = re.sub(r'(_processed|_original_scale)+$', '', base_name)
                        target_out = os.path.join(final_folder, f"{base_name}_processed.mp4")
                        print(f"Rendering gaming split: {c_file} -> {os.path.basename(target_out)}")

                        sub_ass_path = None
                        if can_single_pass_subs and os.path.exists(subs_ass_dir):
                            for cand in (
                                os.path.join(subs_ass_dir, f"{base_name}.ass"),
                                os.path.join(subs_ass_dir, f"{clean_clip_name}.ass"),
                                os.path.join(subs_ass_dir, f"output{idx:03d}.ass"),
                                os.path.join(subs_ass_dir, f"{base_name}_processed.ass"),
                            ):
                                if os.path.exists(cand):
                                    sub_ass_path = cand
                                    break

                        render_res = gaming_split.render_gaming_split_clip(
                            input_path=c_path,
                            output_path=target_out,
                            facecam_box=args.gaming_facecam,
                            gameplay_box=args.gaming_gameplay,
                            layout=getattr(args, "gaming_layout", "split_30_70") or "split_30_70",
                            killfeed_box=getattr(args, "gaming_killfeed", None),
                            subtitle_ass_path=sub_ass_path,
                        )
                        return idx, base_name, clean_clip_name, target_out, render_res

                    if cut_files:
                        with concurrent.futures.ThreadPoolExecutor(max_workers=pool_workers) as executor:
                            futures = [executor.submit(_render_gaming_task, (idx, c_file)) for idx, c_file in enumerate(cut_files)]
                            for f in concurrent.futures.as_completed(futures):
                                idx, base_name, clean_clip_name, target_out, render_res = f.result()
                                if getattr(render_res, "subtitles_burned", False) is True:
                                    subtitled_gaming_clips.add(base_name)
                                    subtitled_gaming_clips.add(f"{base_name}_processed")
                                    subtitled_gaming_clips.add(clean_clip_name)
                                    if os.path.exists(target_out):
                                        burned_folder = os.path.join(project_folder, "burned_sub")
                                        os.makedirs(burned_folder, exist_ok=True)
                                        shutil.copy2(target_out, os.path.join(burned_folder, f"{clean_clip_name}.mp4"))

                                face_modes[f"output{idx:03d}"] = getattr(args, "gaming_layout", "split_30_70") or "gaming_split"

                    face_modes = dict(sorted(face_modes.items()))
                    modes_file = os.path.join(project_folder, "face_modes.json")
                    with open(modes_file, "w", encoding="utf-8") as f:
                        json.dump(face_modes, f, indent=4)
            elif args.manual_crop:
                print(i18n("Manual 9:16 crop framing mode selected..."))
                face_mode = "none"
                from scripts import gaming_split
                cuts_folder = os.path.join(project_folder, "cuts")
                final_folder = os.path.join(project_folder, "final")
                os.makedirs(final_folder, exist_ok=True)
                face_modes = {}
                cut_files = [
                    f for f in sorted(os.listdir(cuts_folder))
                    if f.endswith(".mp4") and "input" not in f.lower()
                ] if os.path.exists(cuts_folder) else []

                render_workers = getattr(args, "max_render_workers", None)
                if render_workers is None or render_workers < 1:
                    render_workers = gaming_split.get_max_render_workers()
                pool_workers = min(render_workers, len(cut_files)) if cut_files else 1

                def _render_manual_crop_task(task_args):
                    idx, c_file = task_args
                    c_path = os.path.join(cuts_folder, c_file)
                    base_name = c_file.replace("_original_scale.mp4", "").replace(".mp4", "")
                    target_out = os.path.join(final_folder, f"{base_name}_processed.mp4")
                    print(f"Rendering manual 9:16 crop: {c_file} -> {os.path.basename(target_out)}")
                    gaming_split.render_manual_crop_clip(
                        input_path=c_path,
                        output_path=target_out,
                        crop_box=args.manual_crop
                    )
                    return idx

                if cut_files:
                    with concurrent.futures.ThreadPoolExecutor(max_workers=pool_workers) as executor:
                        futures = [executor.submit(_render_manual_crop_task, (idx, c_file)) for idx, c_file in enumerate(cut_files)]
                        for f in concurrent.futures.as_completed(futures):
                            idx = f.result()
                            face_modes[f"output{idx:03d}"] = "none"

                face_modes = dict(sorted(face_modes.items()))
                modes_file = os.path.join(project_folder, "face_modes.json")
                with open(modes_file, "w", encoding="utf-8") as f:
                    json.dump(face_modes, f, indent=4)
            elif face_mode == "none":
                print(i18n("Face mode none selected. Skipping face detection and preserving source framing..."), flush=True)
                preserve_segments.preserve_original_scale(project_folder=project_folder)
            else:
                print(i18n("Editing video with {} (Mode: {})...").format(face_model, face_mode), flush=True)

                from scripts import edit_video

                # Parse dead zone safely
                try:
                    dead_zone_val = float(args.face_dead_zone)
                except:
                    dead_zone_val = 40.0

                edit_video.edit(
                    project_folder=project_folder,
                    face_model=face_model,
                    face_mode=face_mode,
                    detection_period=detection_intervals,
                    filter_threshold=args.face_filter_threshold,
                    two_face_threshold=args.face_two_threshold,
                    confidence_threshold=args.face_confidence_threshold,
                    dead_zone=dead_zone_val,
                    focus_active_speaker=args.focus_active_speaker,
                    active_speaker_mar=args.active_speaker_mar,
                    active_speaker_score_diff=args.active_speaker_score_diff,
                    include_motion=args.include_motion,
                    active_speaker_motion_deadzone=args.active_speaker_motion_threshold,
                    active_speaker_motion_sensitivity=args.active_speaker_motion_sensitivity,
                    active_speaker_decay=args.active_speaker_decay,
                    camera_transition=args.camera_transition,
                    min_cut_hold_seconds=args.min_cut_hold,
                    segments_data=viral_segments.get("segments", []) if viral_segments else None,
                    no_face_mode=args.no_face_mode
                )


        else:
            print(i18n("Workflow 3: Skipping Face Crop."))
            # Rename existing files if viral_segments available (since edit_video didn't run)
            if viral_segments and "segments" in viral_segments:
                 segments_data = viral_segments.get("segments", [])
                 final_folder = os.path.join(project_folder, "final")
                 subs_folder = os.path.join(project_folder, "subs")
                 
                 print(i18n("Renaming existing files with titles..."))
                 for idx, segment in enumerate(segments_data):
                     title = segment.get("title", f"Segment_{idx}")
                     safe_title = "".join([c for c in title if c.isalnum() or c in " _-"]).strip()
                     safe_title = safe_title.replace(" ", "_")[:60]
                     
                     new_base_name = f"{idx:03d}_{safe_title}"
                     
                     # 1. MP4
                     old_mp4_name = f"final-output{idx:03d}_processed.mp4"
                     old_mp4_path = os.path.join(final_folder, old_mp4_name)
                     new_mp4_path = os.path.join(final_folder, f"{new_base_name}.mp4")
                     if os.path.exists(old_mp4_path) and not os.path.exists(new_mp4_path):
                         os.rename(old_mp4_path, new_mp4_path)
                         print(f"Renamed (Workflow 3): {old_mp4_name} -> {new_base_name}.mp4")

                     # 2. JSON Sub
                     old_json_name = f"final-output{idx:03d}_processed.json"
                     old_json_path = os.path.join(subs_folder, old_json_name)
                     new_json_path = os.path.join(subs_folder, f"{new_base_name}_processed.json")
                     if os.path.exists(old_json_path) and not os.path.exists(new_json_path):
                         os.rename(old_json_path, new_json_path)
                         print(f"Renamed (Workflow 3): {old_json_name} -> {new_base_name}_processed.json")
                         
                     # 3. Timeline
                     old_tl_name = f"temp_video_no_audio_{idx}_timeline.json"
                     old_tl_path = os.path.join(final_folder, old_tl_name)
                     new_tl_path = os.path.join(final_folder, f"{new_base_name}_timeline.json")
                     if os.path.exists(old_tl_path) and not os.path.exists(new_tl_path):
                         os.rename(old_tl_path, new_tl_path)
                         print(f"Renamed (Workflow 3): {old_tl_name} -> {new_base_name}_timeline.json")

        # 6. Branding and subtitles
        burn_subtitles_option = True

        if burn_subtitles_option:
            if watermark_config["mode"] != "disabled":
                print(
                    i18n(
                        "Applying watermark before subtitles..."
                    ),
                    flush=True,
                )

            print(i18n("Processing subtitles..."), flush=True)
            # transcribe_cuts removido: JSON de legenda já é gerado no corte
            # transcribe_cuts.transcribe(project_folder=project_folder)
            
            # --- Translation Integration ---
            if args.translate_target and args.translate_target.lower() != "none":
                 print(i18n("Translating subtitles to: {}").format(args.translate_target))
                 import asyncio
                 try:
                    asyncio.run(translate_json.translate_project_subs(project_folder, args.translate_target))
                 except Exception as e:
                    print(i18n("Translation failed: {}").format(e))
            # -------------------------------

            sub_config = get_subtitle_config(args.subtitle_config)
            if getattr(args, "orientation", None) == "9:16_gaming_split":
                layout_val = getattr(args, "gaming_layout", "split_30_70") or "9:16_gaming_split"
                sub_config["layout_mode"] = layout_val
                if sub_config.get("vertical_position") == 210:
                    layout_v_pos = {
                        "split_30_70": 400,
                        "split_40_60": 350,
                        "floating_pip": 120,
                        "blurred_bg": 180,
                    }
                    sub_config["vertical_position"] = layout_v_pos.get(layout_val, 400)
            if "enable_hook_header" not in sub_config:
                sub_config["enable_hook_header"] = args.enable_hook_header
            if "hook_header_style" not in sub_config:
                sub_config["hook_header_style"] = args.hook_header_style

            # Passa o dicionário desempacotado como argumentos, mais o project_folder
            try:
                adjust_subtitles.adjust(
                    project_folder=project_folder,
                    **sub_config,
                )

                if getattr(args, "enable_html_broll", False):
                    broll_cache_dir = os.path.join(project_folder, "broll_cache")
                    os.makedirs(broll_cache_dir, exist_ok=True)
                    if viral_segments and "segments" in viral_segments:
                        from scripts import broll_renderer
                        for idx, segment in enumerate(viral_segments.get("segments", [])):
                            title = segment.get("title", f"Segment_{idx}")
                            safe_title = "".join([c for c in title if c.isalnum() or c in " _-"]).strip().replace(" ", "_")[:60]
                            clean_clip_name = f"{idx:03d}_{safe_title}"
                            for b_idx, b_item in enumerate(segment.get("broll_items", [])):
                                if not b_item.get("video_path") or not os.path.exists(b_item["video_path"]):
                                    tpl_id = b_item.get("template_id")
                                    if tpl_id:
                                        out_webm = os.path.join(broll_cache_dir, f"{clean_clip_name}_broll_{b_idx}.webm")
                                        broll_renderer.render_broll_clip(
                                            template_id=tpl_id,
                                            data=b_item.get("data", {}),
                                            duration=float(b_item.get("duration", 3.0)),
                                            output_path=out_webm,
                                        )
                                        b_item["video_path"] = out_webm

                burn_subtitles.burn(
                    project_folder=project_folder,
                    watermark_config=watermark_config,
                    enable_html_broll=getattr(args, "enable_html_broll", False),
                    enable_broll_sfx=getattr(args, "enable_broll_sfx", True),
                    broll_sfx_volume=getattr(args, "broll_sfx_volume", 0.35),
                    skip_clips=subtitled_gaming_clips,
                    max_workers=getattr(args, "max_render_workers", None),
                )
            except FileNotFoundError as fnf_error:
                print(i18n("\n[ERROR] Subtitle processing failed: {}").format(str(fnf_error)))
                print(i18n("Tip: If you are using Workflow 3 (Subtitles Only), ensure the 'subs' folder exists and contains valid JSON files."))
                sys.exit(1)
            except Exception as e:
                print(i18n("\n[ERROR] Unexpected error during subtitle processing: {}").format(str(e)))
                raise e
        else:
            print(i18n("Subtitle burning skipped."))

        # Organização Final (Opcional, pois agora já está tudo em project_folder)
        # organize_output.organize(project_folder=project_folder)

        # --- Save Processing Configuration ---
        try:
            # Determine AI Model used
            used_ai_model = args.ai_model_name
            if not used_ai_model and ai_backend != "manual":
                if ai_backend == "gemini":
                    used_ai_model = api_config.get("gemini", {}).get("model", "default")
                elif ai_backend == "g4f":
                    used_ai_model = api_config.get("g4f", {}).get("model", "default")
            
            # Ensure sub_config exists
            current_sub_config = sub_config if 'sub_config' in locals() else get_subtitle_config(args.subtitle_config)
            
            final_config = {
                "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
                "workflow": workflow_choice,
                "ai_config": {
                    "backend": ai_backend,
                    "model_name": used_ai_model,
                    "viral_mode": viral_mode,
                    "themes": themes,
                    "num_segments": num_segments,
                    "chunk_size": args.chunk_size
                },
                "transcription_config": {
                    "model": args.model,
                    "language": args.language,
                    "preset": args.whisper_preset,
                    "batch_size": args.whisper_batch_size,
                    "chunk_size": args.whisper_chunk_size,
                    "prompt_file": args.prompt_file,
                    "whisper_prompt": args.whisper_prompt,
                },
                "face_config": {
                    "model": face_model,
                    "mode": face_mode,
                    "detect_interval": args.face_detect_interval,
                    "filter_threshold": args.face_filter_threshold,
                    "two_face_threshold": args.face_two_threshold,
                    "confidence_threshold": args.face_confidence_threshold,
                    "dead_zone": args.face_dead_zone,
                    "camera_transition": args.camera_transition,
                    "min_cut_hold_seconds": args.min_cut_hold,
                    "focus_active_speaker": args.focus_active_speaker,
                    "active_speaker_mar": args.active_speaker_mar,
                    "active_speaker_score_diff": args.active_speaker_score_diff,
                    "include_motion": args.include_motion
                },
                "video_config": {
                    "min_duration": args.min_duration,
                    "max_duration": args.max_duration,
                    "whisper_model": args.model
                },
                "watermark_config": watermark_config,
                "subtitle_config": current_sub_config
            }

            config_save_path = os.path.join(project_folder, "process_config.json")
            with open(config_save_path, "w", encoding="utf-8") as f:
                json.dump(final_config, f, indent=4, ensure_ascii=False)
            print(i18n("Configuration saved to: {}").format(config_save_path))
            
        except Exception as e:
            print(i18n("Error saving configuration JSON: {}").format(e))
        # -------------------------------------

        print(i18n("Process completed! Check your results in: {}").format(project_folder), flush=True)

    except Exception as e:
        print(i18n("\nAn error occurred: {}").format(str(e)))
        import traceback
        traceback.print_exc()
        sys.exit(1)

if __name__ == "__main__":
    main()
