import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import DemoApp from './App.tsx';
import '../src/styles.css';
import './demo.css';

const container = document.getElementById('root');
if (!container) throw new Error('缺少 #root 挂载节点');

createRoot(container).render(
  <StrictMode>
    <DemoApp />
  </StrictMode>,
);
