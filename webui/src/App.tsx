import { useState } from 'react'
import { Link, Route, Routes, useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Terminal } from '@/components/console/Terminal'
import { DataExplorer } from '@/components/data/DataExplorer'
import { EnvironmentCheck } from '@/components/env/EnvironmentCheck'
import { Sidebar } from '@/components/layout/Sidebar'
import styles from '@/components/layout/Layout.module.css'

// Phase 4 后续 task 会在这些路径下挂真实页面组件。
// 当前只放占位文本，确保路由表 / 导航 / 三秒可加载。

function PagePlaceholder({ name }: { name: string }) {
  return (
    <main style={{ padding: '24px', fontFamily: 'system-ui, sans-serif' }}>
      <h1 style={{ fontSize: 20, marginBottom: 12 }}>{name}</h1>
      <p style={{ color: '#666' }}>Phase 4 后续 task 补齐</p>
    </main>
  )
}

function Home() {
  const { t } = useTranslation(['common', 'nav'])
  return (
    <main style={{ padding: '24px', fontFamily: 'system-ui, sans-serif' }}>
      <h1 style={{ fontSize: 24, marginBottom: 4 }}>{t('common:app_name')}</h1>
      <p style={{ color: '#666', marginBottom: 24 }}>{t('common:app_subtitle')}</p>
      <nav style={{ display: 'flex', gap: 16 }}>
        <Link to="/config">{t('nav:config')}</Link>
        <Link to="/console">{t('nav:console')}</Link>
        <Link to="/data">{t('nav:data')}</Link>
        <Link to="/env">{t('nav:env')}</Link>
      </nav>
    </main>
  )
}

function ConfigPage() {
  return <PagePlaceholder name="EMRCheckConfigPanel" />
}

function ConsolePage() {
  return (
    <main style={{ padding: '24px', fontFamily: 'system-ui, sans-serif' }}>
      <Terminal />
    </main>
  )
}

function DataPage() {
  return <DataExplorer />
}

function EnvPage() {
  const navigate = useNavigate()
  return (
    <EnvironmentCheck
      onSkipped={() => navigate('/config')}
      onAllOk={() => {
        // 全部通过时不自动跳转——给医务科确认时间，避免误操作
      }}
    />
  )
}

function DisclaimerModal({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation(['license'])
  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-label={t('title')}
      data-testid="disclaimer-modal"
      style={{
        position: 'fixed',
        inset: 0,
        background: 'rgba(15, 23, 42, 0.4)',
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        zIndex: 50,
      }}
      onClick={onClose}
    >
      <div
        onClick={(e) => e.stopPropagation()}
        style={{
          maxWidth: 480,
          width: '90%',
          background: '#ffffff',
          color: '#1f2328',
          padding: 24,
          borderRadius: 12,
          boxShadow: '0 12px 32px rgba(0,0,0,0.2)',
          fontFamily: 'system-ui, -apple-system, sans-serif',
        }}
      >
        <h2 style={{ fontSize: 18, marginBottom: 12 }}>{t('title')}</h2>
        <p style={{ fontSize: 14, lineHeight: 1.6, color: '#57606a', marginBottom: 16 }}>
          {t('content')}
        </p>
        <button
          type="button"
          onClick={onClose}
          style={{
            padding: '6px 16px',
            background: '#0969da',
            color: '#ffffff',
            border: 'none',
            borderRadius: 6,
            cursor: 'pointer',
            fontSize: 14,
          }}
        >
          知道了
        </button>
      </div>
    </div>
  )
}

function Shell() {
  const [disclaimerOpen, setDisclaimerOpen] = useState(false)
  return (
    <>
      <Sidebar onShowDisclaimer={() => setDisclaimerOpen(true)} />
      <Routes>
        <Route path="/" element={<Home />} />
        <Route path="/config" element={<ConfigPage />} />
        <Route path="/console" element={<ConsolePage />} />
        <Route path="/data" element={<DataPage />} />
        <Route path="/env" element={<EnvPage />} />
        <Route path="*" element={<PagePlaceholder name="404" />} />
      </Routes>
      {disclaimerOpen && <DisclaimerModal onClose={() => setDisclaimerOpen(false)} />}
      {/* 全局兜底样式：保证 sidebar 与正文间距 */}
      <div style={{ display: 'none' }} className={styles.sidebar} aria-hidden="true" />
    </>
  )
}

export default function App() {
  return <Shell />
}
