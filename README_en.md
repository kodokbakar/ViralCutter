# ViralCutter
[![Discord](https://dcbadge.limes.pink/api/server/tAdPHFAbud)](https://discord.gg/tAdPHFAbud)<br>

**100% Free, Local, and Unlimited Open-Source Alternative to Opus Clip**  
Turn long YouTube videos into viral shorts optimized for TikTok, Instagram Reels, and YouTube Shorts – with state-of-the-art AI, dynamic captions, precise *face tracking*, and automatic translation. All running on your machine.

[![Stars](https://img.shields.io/github/stars/RafaelGodoyEbert/ViralCutter?style=social)](https://github.com/RafaelGodoyEbert/ViralCutter/stargazers)
[![Forks](https://img.shields.io/github/forks/RafaelGodoyEbert/ViralCutter?style=social)](https://github.com/RafaelGodoyEbert/ViralCutter/network/members)
[![Open in Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/drive/1UZKzeqjIeEyvq9nPx7s_4mU6xlkZQn_R?usp=sharing)

[English](README_en.md) • [Português](README.md)

## Why is ViralCutter a "Game Changer"?

Forget expensive subscriptions and minute limits. ViralCutter offers unlimited power on your own hardware.

| Feature | ViralCutter (Open-Source) | Opus Clip / Klap / Munch (SaaS) |
| :--- | :--- | :--- |
| **Price** | **Free & Unlimited** | $20–$100/mo + minute limits |
| **Privacy** | **100% Local** (Your data never leaves your PC) | Upload to third-party cloud |
| **AI & LLM** | **Flexible**: Gemini (Free), GPT-4, **Local GGUF (Offline)** | Only what they offer |
| **Face Tracking** | **Split Screen (2 faces)**, Active Speaker (Exp.), Auto | Basic or extra cost |
| **Translation** | **Yes** (Translate captions to 10+ languages) | Limited features |
| **Editing** | **Export XML to Premiere Pro** (Beta) | Limited web editor |
| **Watermark** | **ZERO** | Yes (on free plans) |

**Professional results, total privacy, and zero cost.**

## Key Features 🚀

-   🤖 **AI Viral Cut**: Automatically identifies hooks and engaging moments using **Gemini**, **GPT-4**, or **Local LLMs (Llama 3, DeepSeek, etc)**.
-   🗣️ **Ultra-Precise Transcription**: Powered by **WhisperX** with GPU acceleration for perfect subtitles.
-   🎨 **Dynamic Captions**: "Hormozi" style with word-by-word highlights, vibrant colors, emojis, and full customization.
-   🎥 **Auto Camera Direction**:
    -   **Auto-Crop 9:16**: Transforms horizontal to vertical while keeping the focus.
    -   **Smart Split Screen**: Detects 2 people talking and automatically splits the screen.
    -   **Active Speaker (Experimental)**: The camera cuts to whoever is speaking.
-   🎮 **Gaming Mode & Multi-Layouts (9:16)**:
    -   **Multi-Layout Engine**: `split_30_70` (Default), `split_40_60`, `floating_pip`, `blurred_bg` (selectable via WebUI or `--gaming-layout`).
    -   **Secondary Killfeed / HUD Overlay**: Dedicated crop and overlay box for killfeed or minimap HUD (`--gaming-killfeed "x,y,w,h"`).
    -   **Dynamic Subtitles for Gaming**: Animated ASS pop tags on shout keywords and RMS audio spikes (`POP_TAG`), with layout-aware vertical margins to avoid HUD/facecam overlaps.
    -   **Silence-Aware Clutch Buildup**: Dynamic expansion of pre-climax window during clutch silences ($Z < -0.2$ for $\ge 5.0$s), keeping build-up tension intact.
    -   *CLI Example*:
        ```bash
        python main_improved.py --url "<URL>" --pipeline-mode gaming --orientation 9:16_gaming_split --gaming-layout split_30_70 --gaming-killfeed "0.70,0.05,0.26,0.13"
        ```
-   🌍 **Video Translation**: Automatically generate translated subtitles (e.g., English Video -> Portuguese Subtitles).
-   💾 **Quality & Control**: Choose resolution (up to 4K/Best), format output, and save processing configurations.
-   ⚡ **Performance**: Transcription with "slicing" (process 1x, cut N times) and ultra-fast installation via `uv`.
-   🖥️ **Modern Interface**: Gradio WebUI, Dark Mode, Project Gallery, and integrated Subtitle Editor.
-   🔌 **Antigravity MCP (Zero External AI API Keys)**: Connect an MCP agent directly to ViralCutter so the agent curates viral moments, hooks, and B-roll while ViralCutter handles WhisperX, face tracking, and FFmpeg locally or on Colab.

## Web Interface (Inspired by Opus Clip)
![WebUI Home](https://github.com/user-attachments/assets/ba147149-fc5f-48fc-a03c-fc86b5dc0568)
*Intuitive control panel with fine-tuning for AI and rendering.*

![WebUi Library](https://github.com/user-attachments/assets/b0204e4b-0e5d-4ee4-b7b4-cac044b76c24)
*Library: OpusClip-style gallery and intuitive controls*

## Local Installation (Super Fast ⚡)

### Prerequisites (From Scratch Setup)

To run ViralCutter on a fresh computer, you need to install the following core tools:

1. **Visual Studio C++ Build Tools**
   Required to compile `insightface` and avoid "Cpp/Visual Studio" setup errors.
   - Download [Microsoft C++ Build Tools](https://visualstudio.microsoft.com/visual-cpp-build-tools/).
   - Run the installer and check the **"Desktop development with C++"** box.
   - Ensure *Windows 10/11 SDK* and *MSVC v143 - VS 2022 C++* are checked on the right panel, then click install. Restart your PC if prompted.

2. **Python (3.10.x or 3.11.x recommended)**
   - Download from [python.org/downloads](https://www.python.org/downloads/).
   - ⚠️ **VERY IMPORTANT:** On the very first setup screen, mark the checkbox **"Add Python to PATH"** at the bottom before clicking install.

3. **FFmpeg** (Audio/Video Processing Engine)
   - The easiest way on Windows is to open your terminal (PowerShell) as Administrator and run:
     `winget install ffmpeg`
   - Restart the terminal and type `ffmpeg -version` to confirm it works.

4. **Video Card Drivers (NVIDIA)**
   - Keep your drivers updated (via GeForce Experience or the Nvidia website) to support CUDA 12.4+ acceleration.
   - **NVIDIA GPU** is highly recommended for speed and local AI operations.

---

### Step-by-Step Installation

1.  **Install Dependencies via Script**
    Open the ViralCutter folder and double-click **one of the installers** below:
    *   `install_dependencies.bat`: **Standard** installation (Recommended). Faster and fail-proof. Uses cloud AIs like Gemini (Free) and GPT-4.
    *   `install_dependencies_advanced_LocalLLM.bat`: **Advanced** installation. Dedicated for users who want to run full offline AIs on their hardware (Llama 3, etc). Requires a good GPU and *C++ Build Tools*.
    
    *(Both use the `uv` package manager to set everything up automatically).*

2.  **Configure AI (Optional)**
    -   **Gemini (Recommended/Free)**: Add your key in `api_config.json`.
    -   **Local (GGUF)**: Download your favorite `.gguf` models and place them in the `models/` folder. ViralCutter will detect them automatically.

3.  **Run**
    -   Double-click `run_webui.bat` to open the interface in your browser.
    -   Or use `python main_improved.py` for the CLI version.

## Antigravity MCP Integration (Zero Cloud AI API Keys)

ViralCutter ships a built-in Model Context Protocol (MCP) server so you can drive the entire clipping pipeline from **Antigravity** (or any MCP-compatible client) **without paying for or configuring external Gemini/OpenAI API keys**:

- **How it works**: Your Antigravity agent performs the editorial curation directly—selecting viral segments, writing ALL-CAPS hook titles, scoring clips on ViralCutter's 5-dimension virality rubric, and planning HTML B-roll triggers—while ViralCutter runs **WhisperX**, **face tracking**, and **FFmpeg** rendering locally or on Google Colab.
- **Local Stdio (Auto-Discovery)**: Opening this repository in Antigravity automatically discovers `.agents/plugins/viralcutter-mcp/` (`mcp_config.json` + `skills/viralcutter/SKILL.md`), which launches `scripts/launch_mcp.py` using your local `.venv` Python automatically.
- **Remote / Google Colab (Streamable HTTP `/mcp`)**:
  1. Start ViralCutter with tunneling on Colab or a remote GPU machine:
     ```bash
     python -m webui.runner --colab
     ```
  2. Copy the printed `<public_url>/mcp` endpoint and `VIRALCUTTER_MCP_TOKEN` into your local MCP config (see `.agents/plugins/viralcutter-mcp/mcp_config.remote.example.json`) using `Authorization: Bearer <token>`.
- **Try this prompt right away**:
  > *"Transcribe https://www.youtube.com/watch?v=YOUR_VIDEO_ID with ViralCutter, pick the top 5 viral moments (30–60s), and render them in 9:16 using the Hormozi (Classic) subtitle preset."*

## Output Examples

**Viral Clip with Highlight Captions**  
<video src="https://github.com/user-attachments/assets/7a32edce-fa29-4693-985f-2b12313362f3" controls></video>

**Direct Comparison: Opus Clip vs ViralCutter** (same input video)  
<video src="https://github.com/user-attachments/assets/12916792-dc0e-4f63-a76b-5698946f50f4" controls></video>

**2-Face Split Screen Mode**  
<video src="https://github.com/user-attachments/assets/f5ce5168-04a2-4c9b-9408-949a5400d020" controls></video>

## Roadmap (TODO)

- [x] Release code
- [ ] Permanent Demo on Hugging Face Spaces
- [x] Two face in the cut (Split Screen)
- [x] Custom caption and burn
- [x] Make the code faster
- [x] 100% Local AI Models (Ollama/Llama/GGUF)
- [x] Automatic caption translation
- [x] The cut follows the face as it moves
- [x] XML Export to Premiere Pro (Beta)
- [ ] Automatic background music (Auto-Duck)
- [ ] Direct upload to TikTok/YouTube/Instagram
- [ ] More framing formats (beyond 9:16)
- [ ] Optional Watermark

---

## Contribute!

ViralCutter is community-maintained. Join us to democratize AI content creation!
-   **Discord**: [AI Hub Brasil](https://discord.gg/aihubbrasil)
-   **Github**: Give us a ⭐ star if this project helped you!

**Current Version**: 0.8v Alpha
*ViralCutter: Because viral clips shouldn't cost a fortune.* 🚀
