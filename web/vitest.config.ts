import { defineConfig } from 'vitest/config';

/**
 * 前端单测运行器（vitest，与 Vite 同生态）。
 * 只覆盖无 DOM 渲染依赖的纯逻辑：fullscreen 用注入的 fake document，
 * 因此使用 node 环境，不为组件测试引入 jsdom。
 * 注意：本文件优先于 vite.config.ts 被 vitest 加载，
 * 从而不会触发构建期的 demo 静态站投影插件。
 */
export default defineConfig({
  test: {
    environment: 'node',
    include: ['src/**/*.test.ts'],
    clearMocks: true,
    restoreMocks: true,
  },
});
