import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import './styles.css';

const root = document.getElementById('root');
if (!root) throw new Error('Missing application root');

// The engineering foundation deliberately renders no business page.
createRoot(root).render(<StrictMode>{null}</StrictMode>);
