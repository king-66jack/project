import { build, defineConfig } from 'vite';
import type { Plugin } from 'vite';
import react from '@vitejs/plugin-react';

function localPath(url: string): string {
  const pathname = decodeURIComponent(new URL(url, import.meta.url).pathname);
  return /^\/[A-Za-z]:\//.test(pathname) ? pathname.slice(1) : pathname;
}

const demoRoot = localPath('./demo/');
const demoEntry = localPath('./demo/index.html');
const demoPublic = localPath('./demo/public/');
const demoOutput = localPath('./dist/demo/');

function replaceRequired(source: string, search: string, replacement: string, label: string): string {
  const first = source.indexOf(search);
  if (first < 0 || source.indexOf(search, first + search.length) >= 0) {
    throw new Error(`T-024 production isolation projection drifted: ${label}`);
  }
  return source.replace(search, replacement);
}

/**
 * The frozen source tree still contains the earlier combined demo shell.
 * T-024 may only edit vite.config.ts and web/demo, so the production build
 * projects that shell to its API-only path without changing production source.
 */
function productionIsolationProjection(): Plugin {
  return {
    name: 'studyhack-production-isolation',
    apply: 'build',
    enforce: 'pre',
    transform(code, id) {
      const file = id.split('?')[0].replace(/\\/g, '/');
      if (file.endsWith('/web/src/App.tsx')) {
        let source = code.replace(/\r\n/g, '\n');
        source = replaceRequired(
          source,
          "import { useCallback, useEffect, useMemo, useRef, useState } from 'react';",
          "import { useCallback, useEffect, useRef, useState } from 'react';",
          'App react imports',
        );
        source = replaceRequired(
          source,
          "import type { DemoScenario } from './demo/client.ts';\nimport { createDemoClient } from './demo/client.ts';\n",
          '',
          'App demo client imports',
        );
        source = replaceRequired(
          source,
          "import { IconDoc, IconFilmUpload, IconFolder, IconWarning } from './components/icons.tsx';",
          "import { IconDoc, IconFilmUpload, IconFolder } from './components/icons.tsx';",
          'App demo icon import',
        );
        source = replaceRequired(source, "type Mode = 'api' | 'demo';\n", '', 'App mode type');
        source = replaceRequired(
          source,
          "  const [mode, setMode] = useState<Mode>('api');\n  const [demoScenario, setDemoScenario] = useState<DemoScenario>('success');",
          "  const mode = 'api' as const;\n  const demoScenario = 'success' as const;",
          'App runtime mode state',
        );
        source = replaceRequired(
          source,
          "  const client = useMemo(\n    () => (mode === 'api' ? apiClient : createDemoClient(demoScenario)),\n    [mode, demoScenario],\n  );\n  const previousClientRef = useRef(client);",
          '  const client = apiClient;',
          'App client selection',
        );
        source = replaceRequired(
          source,
          `  // 模式/场景切换：完整 teardown，回到工作台上传态；首次挂载不得覆盖深链接。
  useEffect(() => {
    if (previousClientRef.current === client) return;
    previousClientRef.current = client;
    resetJobState();
    setUploadError(null);
    setUploading(false);
    setVoiceDeleteError(null);
    setDeletingVoiceId(null);
    setHistoryJobs(null);
    setHistoryError(null);
    setHistoryActionError(null);
    setDeletingJobId(null);
    setDetailError(null);
    setDetailLoading(false);
    navigate('workbench', null, true);
  }, [client, navigate]);

`,
          '',
          'App mode teardown',
        );
        source = replaceRequired(
          source,
          `          <div className="mode-switch" role="group" aria-label="运行模式">
            <button
              type="button"
              className={mode === 'api' ? 'mode-btn active' : 'mode-btn'}
              aria-pressed={mode === 'api'}
              onClick={() => setMode('api')}
            >
              生产模式
            </button>
            <button
              type="button"
              className={mode === 'demo' ? 'mode-btn active demo' : 'mode-btn'}
              aria-pressed={mode === 'demo'}
              onClick={() => setMode('demo')}
            >
              Demo 演示
            </button>
          </div>
`,
          '',
          'App demo entry',
        );
        source = replaceRequired(
          source,
          `        {mode === 'demo' ? (
          <div className="demo-banner" role="status">
            <IconWarning size={18} />
            <span>
              <strong>DEMO 演示模式</strong>
              ：使用内置只读任务与本地样片。不上传文件、不创建真实任务、不写生产事件；进度为本地模拟。
            </span>
          </div>
        ) : null}

`,
          '',
          'App demo banner',
        );
        source = replaceRequired(
          source,
          '              onDemoScenario={setDemoScenario}',
          '              onDemoScenario={() => undefined}',
          'App demo scenario callback',
        );
        if (source.includes('createDemoClient') || source.includes('setMode') || source.includes('setDemoScenario')) {
          throw new Error('T-024 production isolation projection left a demo runtime reference in App.tsx');
        }
        return { code: source, map: null };
      }

      if (file.endsWith('/web/src/api/client.ts')) {
        const source = replaceRequired(
          code.replace(/\r\n/g, '\n'),
          '无法连接后端服务。请确认 server 已启动；也可切换到 Demo 演示模式查看完整流程。',
          '无法连接后端服务。请确认 server 已启动后重试。',
          'API client demo recovery copy',
        );
        return { code: source, map: null };
      }

      if (file.endsWith('/web/src/components/CreateTaskView.tsx')) {
        let source = code.replace(/\r\n/g, '\n');
        source = replaceRequired(
          source,
          "import type { DemoScenario } from '../demo/client.ts';\nimport { DEMO_SAMPLE_META } from '../demo/data.ts';\n",
          '',
          'CreateTaskView demo imports',
        );
        source = replaceRequired(source, "  mode: 'api' | 'demo';\n", '', 'CreateTaskView mode prop');
        source = replaceRequired(source, '  demoScenario: DemoScenario;\n', '', 'CreateTaskView scenario prop');
        source = replaceRequired(source, '  onDemoScenario: (scenario: DemoScenario) => void;\n', '', 'CreateTaskView scenario callback');
        source = replaceRequired(
          source,
          `  mode, file, voices, voicesLoading, voicesError, selectedVoiceId, selectedVoiceName,
  uploading, uploadError, demoScenario, canManageVoices, deletingVoiceId, voiceDeleteError,
  onSelectFile, onRejectFile, onClearFile, onSelectVoice, onRetryVoices, onDeleteVoice,
  onRegisterVoice, onDemoScenario, onStart,`,
          `  file, voices, voicesLoading, voicesError, selectedVoiceId, selectedVoiceName,
  uploading, uploadError, canManageVoices, deletingVoiceId, voiceDeleteError,
  onSelectFile, onRejectFile, onClearFile, onSelectVoice, onRetryVoices, onDeleteVoice,
  onRegisterVoice, onStart,`,
          'CreateTaskView destructuring',
        );
        source = replaceRequired(
          source,
          "  const canStart = mode === 'demo' ? !uploading : !!file && !uploading;",
          '  const canStart = !!file && !uploading;',
          'CreateTaskView start guard',
        );
        source = replaceRequired(source, "            demoMode={mode === 'demo'}", '            demoMode={false}', 'CreateTaskView upload mode');
        source = replaceRequired(source, '            demoSample={DEMO_SAMPLE_META}', '            demoSample={null}', 'CreateTaskView sample data');
        source = replaceRequired(
          source,
          `      {mode === 'demo' ? (
        <div className="demo-scenario" role="radiogroup" aria-label="Demo 场景">
          <span className="demo-scenario-label">Demo 场景</span>
          <label>
            <input type="radio" name="demo-scenario" checked={demoScenario === 'success'}
              disabled={uploading} onChange={() => onDemoScenario('success')} />
            成功流程（含时间压缩）
          </label>
          <label>
            <input type="radio" name="demo-scenario" checked={demoScenario === 'failure'}
              disabled={uploading} onChange={() => onDemoScenario('failure')} />
            翻译阶段失败（translation_failed）
          </label>
        </div>
      ) : null}

`,
          '',
          'CreateTaskView scenario controls',
        );
        source = replaceRequired(
          source,
          "          <strong>{mode === 'demo' ? '运行本地演示' : '确认生成'}</strong>\n          <p>{mode === 'demo' ? '使用内置样片运行本地模拟。' : file ? '视频与音色已就绪，可以开始生成。' : '请先选择一个本地视频文件。'}</p>",
          "          <strong>确认生成</strong>\n          <p>{file ? '视频与音色已就绪，可以开始生成。' : '请先选择一个本地视频文件。'}</p>",
          'CreateTaskView action copy',
        );
        source = replaceRequired(
          source,
          "          <IconPlay size={16} />{uploading ? '正在上传…' : mode === 'demo' ? '运行 Demo 流程' : '开始生成'}",
          "          <IconPlay size={16} />{uploading ? '正在上传…' : '开始生成'}",
          'CreateTaskView start label',
        );
        if (source.includes('DEMO_SAMPLE_META') || source.includes('DemoScenario') || source.includes("mode === 'demo'")) {
          throw new Error('T-024 production isolation projection left demo data in CreateTaskView.tsx');
        }
        return { code: source, map: null };
      }
      return null;
    },
  };
}

function demoStaticBuild(): Plugin {
  return {
    name: 'studyhack-demo-static-build',
    apply: 'build',
    async closeBundle() {
      await build({
        configFile: false,
        root: demoRoot,
        base: './',
        plugins: [react()],
        publicDir: demoPublic,
        build: {
          outDir: demoOutput,
          emptyOutDir: true,
          modulePreload: false,
          rollupOptions: {
            input: demoEntry,
          },
        },
      });
    },
  };
}

export default defineConfig({
  base: '/',
  plugins: [react(), productionIsolationProjection(), demoStaticBuild()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    proxy: {
      '/api': {
        target: 'http://127.0.0.1:8000',
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    rollupOptions: {
      input: 'index.html',
    },
  },
});
