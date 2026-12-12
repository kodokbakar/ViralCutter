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
});
