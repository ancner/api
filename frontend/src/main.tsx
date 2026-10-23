import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router';
import { App } from './app/app';
import { createApplicationSession } from './app/session';
import './styles.css';
import { DeploymentGate } from './features/setup/deployment-gate';

const root = document.getElementById('root');
if (!root) throw new Error('Missing application root');

// Created once outside StrictMode: initialization and refresh share one coordinator.
const application = createApplicationSession();
createRoot(root).render(
  <StrictMode>
    <BrowserRouter>
      <DeploymentGate>
        <App application={application} />
      </DeploymentGate>
    </BrowserRouter>
  </StrictMode>,
);
