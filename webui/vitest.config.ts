/// <reference types="vitest" />
import { defineConfig, mergeConfig } from 'vitest/config';
import viteConfig from './vite.config';

// 独立 vitest 配置：与 vite 共享 plugin / alias / proxy，
// 在此之上叠加 jsdom + globals + setupFiles + coverage 阈值。
// 文档：https://vitest.dev/config/
export default mergeConfig(
  viteConfig,
  defineConfig({
    test: {
      globals: true,
      environment: 'jsdom',
      setupFiles: ['./src/test-setup.ts'],
      css: true,
      include: ['src/**/*.{test,spec}.{ts,tsx}'],
      // 覆盖率门槛：emrIdParser / ConfigPanel / Terminal / DataExplorer / EnvironmentCheck
      // 等核心模块 ≥ 60%，便于跨轮回归守住命中清单与配置面板的真实算法路径。
      coverage: {
        provider: 'v8',
        reporter: ['text', 'text-summary', 'html'],
        include: [
          'src/lib/**',
          'src/components/**/*.{ts,tsx}',
          'src/hooks/**',
          'src/i18n/**',
        ],
        exclude: [
          'src/**/*.test.{ts,tsx}',
          'src/test-setup.ts',
          'src/main.tsx',
          'src/vite-env.d.ts',
        ],
        thresholds: {
          lines: 60,
          functions: 60,
          branches: 50,
          statements: 60,
        },
      },
    },
  })
);
