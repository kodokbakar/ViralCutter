import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { GeneratorTab } from '../components/GeneratorTab';
import { SubtitlesTab } from '../components/SubtitlesTab';
import { JobConsole } from '../components/JobConsole';
import { jobsApi, systemApi, previewApi } from '../api/client';

class MockEventSource {
  url: string;
  listeners: Record<string, ((event: unknown) => void)[]> = {};
  onmessage: ((event: unknown) => void) | null = null;
  onerror: ((event: unknown) => void) | null = null;
  closed = false;

  constructor(url: string) {
    this.url = url;
  }

  addEventListener(event: string, handler: (event: unknown) => void) {
    if (!this.listeners[event]) {
      this.listeners[event] = [];
    }
    this.listeners[event].push(handler);
  }

  removeEventListener(event: string, handler: (event: unknown) => void) {
    if (this.listeners[event]) {
      this.listeners[event] = this.listeners[event].filter((h) => h !== handler);
    }
  }

  close() {
    this.closed = true;
  }
}

function setNativeValue(element: HTMLElement, value: string) {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  const tracker = (element as any)._valueTracker;
  if (tracker) {
    tracker.setValue('__force_change__');
  }
  let prototype = Object.getPrototypeOf(element);
  while (prototype && !Object.prototype.hasOwnProperty.call(prototype, 'value')) {
    prototype = Object.getPrototypeOf(prototype);
  }
  const descriptor = prototype ? Object.getOwnPropertyDescriptor(prototype, 'value') : null;
  if (descriptor?.set) {
    descriptor.set.call(element, value);
  } else {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    (element as any).value = value;
  }
  element.dispatchEvent(new Event('input', { bubbles: true }));
  element.dispatchEvent(new Event('change', { bubbles: true }));
}

function renderComponent(element: React.ReactElement) {
  const container = document.createElement('div');
  document.body.appendChild(container);
  const root = createRoot(container);

  act(() => {
    root.render(element);
  });

  return {
    container,
    unmount: () => {
      act(() => {
        root.unmount();
      });
      container.remove();
    },
  };
}

describe('Whisper Indonesian presets, whisper_prompt, and hard-cut camera controls', () => {
  const originalEventSource = globalThis.EventSource;

  beforeEach(() => {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    (globalThis as any).IS_REACT_ACT_ENVIRONMENT = true;
    globalThis.EventSource = MockEventSource as unknown as typeof EventSource;
    vi.restoreAllMocks();
    document.body.textContent = '';
    if (typeof localStorage !== 'undefined' && localStorage.clear) {
      localStorage.clear();
    }
    vi.spyOn(systemApi, 'getPromptTemplate').mockResolvedValue({ template: '' });
    vi.spyOn(previewApi, 'getSampleFrames').mockResolvedValue({ frames: [] });
  });

  afterEach(() => {
    globalThis.EventSource = originalEventSource;
    vi.restoreAllMocks();
    document.body.textContent = '';
    if (typeof localStorage !== 'undefined' && localStorage.clear) {
      localStorage.clear();
    }
  });

  it('includes Indonesian fine-tuned models and custom HF model input in GeneratorTab', async () => {
    const runMock = vi.spyOn(jobsApi, 'run').mockResolvedValue({
      job_id: 'job_whisper_custom',
      status: 'started',
    });
    vi.spyOn(jobsApi, 'streamLogs').mockReturnValue(() => {});

    const { container, unmount } = renderComponent(
      <GeneratorTab defaultVideoPath="/videos/podcast.mp4" defaultProjectName="IndoPodcast" />
    );

    const modelSelect = container.querySelector('#whisper-model-select') as HTMLSelectElement;
    expect(modelSelect).toBeTruthy();

    const optionValues = Array.from(modelSelect.querySelectorAll('option')).map((o) => o.value);
    expect(optionValues).toContain('cahya/faster-whisper-medium-id');
    expect(optionValues).toContain('cobrayyxx/whisper-small-indo-eng-ct2');
    expect(optionValues).toContain('__custom__');
    expect(container.querySelector('#custom-whisper-model-input')).toBeNull();

    // Select custom model option -> reveals custom input
    act(() => {
      setNativeValue(modelSelect, '__custom__');
    });

    const customInput = container.querySelector('#custom-whisper-model-input') as HTMLInputElement;
    expect(customInput).toBeTruthy();

    act(() => {
      setNativeValue(customInput, 'my-org/faster-whisper-id-custom');
    });

    const form = container.querySelector('form');
    await act(async () => {
      form?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });

    expect(runMock).toHaveBeenCalledWith(
      expect.objectContaining({
        model: 'my-org/faster-whisper-id-custom',
      })
    );

    unmount();
  });

  it('sends whisper_prompt, camera_transition, face_dead_zone, and min_cut_hold_seconds in startJob', async () => {
    const runMock = vi.spyOn(jobsApi, 'run').mockResolvedValue({
      job_id: 'job_hardcut_123',
      status: 'started',
    });
    vi.spyOn(jobsApi, 'streamLogs').mockReturnValue(() => {});

    const { container, unmount } = renderComponent(
      <GeneratorTab defaultVideoPath="/videos/podcast.mp4" defaultProjectName="HardCutTest" />
    );

    const promptInput = container.querySelector('#whisper-prompt-input') as HTMLInputElement;
    const transitionSelect = container.querySelector('#camera-transition-select') as HTMLSelectElement;
    const deadZoneInput = container.querySelector('#face-dead-zone-input') as HTMLInputElement;
    const minCutHoldInput = container.querySelector('#min-cut-hold-input') as HTMLInputElement;

    expect(promptInput).toBeTruthy();
    expect(transitionSelect).toBeTruthy();
    expect(deadZoneInput).toBeTruthy();
    expect(minCutHoldInput).toBeTruthy();

    expect(transitionSelect.value).toBe('smooth');
    expect(deadZoneInput.value).toBe('40');
    expect(minCutHoldInput.value).toBe('3');

    act(() => {
      setNativeValue(promptInput, 'dr. Tirta, Marapthon, Fartlek');
      setNativeValue(transitionSelect, 'hard_cut');
      setNativeValue(deadZoneInput, '350');
      setNativeValue(minCutHoldInput, '3.5');
    });

    const form = container.querySelector('form');
    await act(async () => {
      form?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });

    expect(runMock).toHaveBeenCalledWith(
      expect.objectContaining({
        whisper_prompt: 'dr. Tirta, Marapthon, Fartlek',
        camera_transition: 'hard_cut',
        face_dead_zone: '350',
        min_cut_hold_seconds: 3.5,
      })
    );

    unmount();
  });

  it('exposes Indonesian fine-tuned Whisper models in SubtitlesTab and JobConsole', () => {
    const subRender = renderComponent(
      <SubtitlesTab defaultVideoPath="/videos/lecture.mp4" defaultProjectName="SubProj" />
    );
    const subSelect = subRender.container.querySelector('#subtitles-whisper-model') as HTMLSelectElement;
    expect(subSelect).toBeTruthy();
    const subOptions = Array.from(subSelect.querySelectorAll('option')).map((o) => o.value);
    expect(subOptions).toContain('cahya/faster-whisper-medium-id');
    expect(subOptions).toContain('cobrayyxx/whisper-small-indo-eng-ct2');
    subRender.unmount();

    const consoleRender = renderComponent(
      <JobConsole
        activeJob={null}
        onRefreshActiveJob={() => {}}
        defaultVideoPath="/videos/podcast.mp4"
        defaultProjectName="ConsoleProj"
      />
    );
    const consoleSelect = consoleRender.container.querySelector('#console-whisper-model-select') as HTMLSelectElement;
    expect(consoleSelect).toBeTruthy();
    const consoleOptions = Array.from(consoleSelect.querySelectorAll('option')).map((o) => o.value);
    expect(consoleOptions).toContain('cahya/faster-whisper-medium-id');
    expect(consoleOptions).toContain('cobrayyxx/whisper-small-indo-eng-ct2');
    consoleRender.unmount();
  });

  it('falls back to medium when __custom__ is selected with empty or whitespace custom model', async () => {
    const runMock = vi.spyOn(jobsApi, 'run').mockResolvedValue({
      job_id: 'job_whisper_fallback',
      status: 'started',
    });
    vi.spyOn(jobsApi, 'streamLogs').mockReturnValue(() => {});

    const { container, unmount } = renderComponent(
      <GeneratorTab defaultVideoPath="/videos/podcast.mp4" defaultProjectName="FallbackTest" />
    );

    const modelSelect = container.querySelector('#whisper-model-select') as HTMLSelectElement;
    act(() => {
      setNativeValue(modelSelect, '__custom__');
    });

    const customInput = container.querySelector('#custom-whisper-model-input') as HTMLInputElement;
    expect(customInput).toBeTruthy();

    act(() => {
      setNativeValue(customInput, '   ');
    });

    const form = container.querySelector('form');
    await act(async () => {
      form?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });

    expect(runMock).toHaveBeenCalledWith(
      expect.objectContaining({
        model: 'medium',
      })
    );

    unmount();
  });

  it('persists whisper_model, whisper_prompt, camera_transition, face_dead_zone, and min_cut_hold_seconds across remount and resets model on preset change', async () => {
    const runMock = vi.spyOn(jobsApi, 'run').mockResolvedValue({
      job_id: 'job_persist',
      status: 'started',
    });
    vi.spyOn(jobsApi, 'streamLogs').mockReturnValue(() => {});

    const first = renderComponent(
      <GeneratorTab defaultVideoPath="/videos/podcast.mp4" defaultProjectName="PersistTest" />
    );

    const modelSelect1 = first.container.querySelector('#whisper-model-select') as HTMLSelectElement;
    act(() => {
      setNativeValue(modelSelect1, '__custom__');
    });
    const customInput1 = first.container.querySelector('#custom-whisper-model-input') as HTMLInputElement;
    act(() => {
      setNativeValue(customInput1, 'cahya/custom-ct2-id');
      setNativeValue(first.container.querySelector('#whisper-prompt-input') as HTMLInputElement, 'Fartlek, TDEE');
      setNativeValue(first.container.querySelector('#camera-transition-select') as HTMLSelectElement, 'hard_cut');
      setNativeValue(first.container.querySelector('#face-dead-zone-input') as HTMLInputElement, '275');
      setNativeValue(first.container.querySelector('#min-cut-hold-input') as HTMLInputElement, '4.5');
    });

    first.unmount();

    // Remount and verify persisted values survive in DOM and submit payload
    const second = renderComponent(
      <GeneratorTab defaultVideoPath="/videos/podcast.mp4" defaultProjectName="PersistTest" />
    );

    const modelSelect2 = second.container.querySelector('#whisper-model-select') as HTMLSelectElement;
    const customInput2 = second.container.querySelector('#custom-whisper-model-input') as HTMLInputElement;
    expect(modelSelect2.value).toBe('__custom__');
    expect(customInput2).toBeTruthy();
    expect(customInput2.value).toBe('cahya/custom-ct2-id');
    expect((second.container.querySelector('#whisper-prompt-input') as HTMLInputElement).value).toBe('Fartlek, TDEE');
    expect((second.container.querySelector('#camera-transition-select') as HTMLSelectElement).value).toBe('hard_cut');
    expect((second.container.querySelector('#face-dead-zone-input') as HTMLInputElement).value).toBe('275');
    expect((second.container.querySelector('#min-cut-hold-input') as HTMLInputElement).value).toBe('4.5');

    // Switching #generator-preset-select to fast resets model away from __custom__
    const presetSelect = second.container.querySelector('#generator-preset-select') as HTMLSelectElement;
    act(() => {
      setNativeValue(presetSelect, 'fast');
    });

    expect(modelSelect2.value).toBe('tiny');
    expect(second.container.querySelector('#custom-whisper-model-input')).toBeNull();

    const form = second.container.querySelector('form');
    await act(async () => {
      form?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });

    expect(runMock).toHaveBeenCalledWith(
      expect.objectContaining({
        model: 'tiny',
        whisper_prompt: 'Fartlek, TDEE',
        camera_transition: 'hard_cut',
        face_dead_zone: '275',
        min_cut_hold_seconds: 4.5,
      })
    );

    second.unmount();
  });

  it('clamps min_cut_hold_seconds to [0, 10] and omits whitespace-only whisper_prompt', async () => {
    const runMock = vi.spyOn(jobsApi, 'run').mockResolvedValue({
      job_id: 'job_clamp',
      status: 'started',
    });
    vi.spyOn(jobsApi, 'streamLogs').mockReturnValue(() => {});

    const { container, unmount } = renderComponent(
      <GeneratorTab defaultVideoPath="/videos/podcast.mp4" defaultProjectName="ClampTest" />
    );

    const promptInput = container.querySelector('#whisper-prompt-input') as HTMLInputElement;
    const minCutHoldInput = container.querySelector('#min-cut-hold-input') as HTMLInputElement;

    act(() => {
      setNativeValue(promptInput, '   \t  ');
      setNativeValue(minCutHoldInput, '-2');
    });
    expect(minCutHoldInput.value).toBe('0');

    act(() => {
      setNativeValue(minCutHoldInput, '15');
    });
    expect(minCutHoldInput.value).toBe('10');

    act(() => {
      setNativeValue(minCutHoldInput, '');
    });
    expect(minCutHoldInput.value).toBe('0');

    const form = container.querySelector('form');
    await act(async () => {
      form?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });

    expect(runMock).toHaveBeenCalledWith(
      expect.objectContaining({
        whisper_prompt: undefined,
        min_cut_hold_seconds: 0,
      })
    );

    unmount();
  });

  it('supports active_speaker_score_diff values up to 5.0 (e.g. 3.5)', async () => {
    const runMock = vi.spyOn(jobsApi, 'run').mockResolvedValue({
      job_id: 'job_score_diff',
      status: 'started',
    });
    vi.spyOn(jobsApi, 'streamLogs').mockReturnValue(() => {});

    const { container, unmount } = renderComponent(
      <GeneratorTab defaultVideoPath="/videos/podcast.mp4" defaultProjectName="ScoreDiffTest" />
    );

    const advancedBtn = Array.from(container.querySelectorAll('button')).find((b) =>
      b.textContent?.includes('Active Speaker & Motion Controls')
    ) as HTMLButtonElement;
    expect(advancedBtn).toBeTruthy();

    act(() => {
      advancedBtn.click();
    });

    const activeSpeakerCheckbox = Array.from(container.querySelectorAll('label')).find((lbl) =>
      lbl.textContent?.includes('Focus Active Speaker (Mouth Aspect Ratio)')
    )?.querySelector('input[type="checkbox"]') as HTMLInputElement;
    expect(activeSpeakerCheckbox).toBeTruthy();

    act(() => {
      activeSpeakerCheckbox.click();
    });

    const scoreDiffSlider = Array.from(container.querySelectorAll('label'))
      .find((lbl) => lbl.textContent?.startsWith('Score Diff ('))
      ?.parentElement?.querySelector('input[type="range"]') as HTMLInputElement;
    expect(scoreDiffSlider).toBeTruthy();
    expect(scoreDiffSlider.max).toBe('5');

    act(() => {
      setNativeValue(scoreDiffSlider, '3.5');
    });
    expect(scoreDiffSlider.value).toBe('3.5');

    const form = container.querySelector('form');
    await act(async () => {
      form?.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    });

    expect(runMock).toHaveBeenCalledWith(
      expect.objectContaining({
        focus_active_speaker: true,
        active_speaker_score_diff: 3.5,
      })
    );

    unmount();
  });
});
