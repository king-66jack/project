import { afterEach, describe, expect, it, vi, type Mock } from 'vitest';
import { toggleFullscreen } from './fullscreen.ts';

/**
 * node 环境下没有真实 document：按 fullscreen.ts 的契约注入最小 fake，
 * 验证“已在全屏则退出、否则请求目标元素、Promise 被拒静默”三条易回归分支。
 */
const globalWithDocument = globalThis as unknown as { document?: unknown };
const originalDocument = globalWithDocument.document;

function installDocument(active: boolean): {
  doc: { fullscreenElement: Element | null };
  exitFullscreen: Mock<() => Promise<void>>;
} {
  const exitFullscreen = vi.fn<() => Promise<void>>(async () => undefined);
  const doc = { fullscreenElement: active ? ({} as Element) : null, exitFullscreen };
  globalWithDocument.document = doc;
  return { doc, exitFullscreen };
}

function fakeElement(requestFullscreen: () => Promise<void>): Element {
  return { requestFullscreen } as unknown as Element;
}

afterEach(() => {
  if (originalDocument === undefined) delete globalWithDocument.document;
  else globalWithDocument.document = originalDocument;
});

describe('toggleFullscreen', () => {
  it('已在全屏时调用 document.exitFullscreen，且不再请求元素全屏', () => {
    const { doc, exitFullscreen } = installDocument(true);
    const requestFullscreen = vi.fn<() => Promise<void>>(async () => undefined);

    toggleFullscreen(fakeElement(requestFullscreen));

    expect(exitFullscreen).toHaveBeenCalledTimes(1);
    expect(exitFullscreen.mock.contexts[0]).toBe(doc);
    expect(requestFullscreen).not.toHaveBeenCalled();
  });

  it('不在全屏时对目标元素调用 requestFullscreen，且不调用 exitFullscreen', () => {
    const { exitFullscreen } = installDocument(false);
    const requestFullscreen = vi.fn<() => Promise<void>>(async () => undefined);
    const element = fakeElement(requestFullscreen);

    toggleFullscreen(element);

    expect(requestFullscreen).toHaveBeenCalledTimes(1);
    expect(requestFullscreen.mock.contexts[0]).toBe(element);
    expect(exitFullscreen).not.toHaveBeenCalled();
  });

  it('全屏请求或退出被拒绝时静默不抛、不打日志', async () => {
    const errorSpy = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const warnSpy = vi.spyOn(console, 'warn').mockImplementation(() => undefined);

    installDocument(false);
    const requestFullscreen = vi.fn<() => Promise<void>>(() =>
      Promise.reject(new Error('permission denied')),
    );
    const element = fakeElement(requestFullscreen);
    expect(() => toggleFullscreen(element)).not.toThrow();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(requestFullscreen).toHaveBeenCalledTimes(1);

    const { exitFullscreen } = installDocument(true);
    exitFullscreen.mockImplementationOnce(() => Promise.reject(new Error('denied')));
    expect(() => toggleFullscreen(element)).not.toThrow();
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(exitFullscreen).toHaveBeenCalledTimes(1);

    expect(errorSpy).not.toHaveBeenCalled();
    expect(warnSpy).not.toHaveBeenCalled();
  });
});
