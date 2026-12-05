// src/App.jsx
import { useEffect, useState } from 'react';
import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom';
import Sidebar        from './components/Sidebar';
import Navbar         from './components/Navbar';
import Dashboard      from './pages/Dashboard';
import Workloads      from './pages/Workloads';
import SubmitWorkload from './pages/SubmitWorkload';
import Reports        from './pages/Reports';
import Settings       from './pages/Settings';
import Profile        from './pages/Profile';
import Auth           from './pages/Auth';
import { api, clearSession, getToken } from './api';
import './App.css';

export default function App() {
  const [collapsed, setCollapsed] = useState(false);
  const [user, setUser] = useState(null);
  const [isCheckingSession, setIsCheckingSession] = useState(() => Boolean(getToken()));

  useEffect(() => {
    let active = true;
    const onUnauthorized = () => {
      clearSession();
      setUser(null);
      setIsCheckingSession(false);
    };
    window.addEventListener('greencloud:unauthorized', onUnauthorized);
    if (!getToken()) {
      clearSession();
    } else {
      api.me()
        .then((authenticatedUser) => {
          if (active) setUser(authenticatedUser);
        })
        .catch(() => {
          if (active) {
            clearSession();
            setUser(null);
          }
        })
        .finally(() => {
          if (active) setIsCheckingSession(false);
        });
    }
    return () => {
      active = false;
      window.removeEventListener('greencloud:unauthorized', onUnauthorized);
    };
  }, []);

  const protectedLayout = (
    <ProtectedLayout user={user} isCheckingSession={isCheckingSession}>
      <div className="app-shell" data-sidebar-collapsed={collapsed}>
        <Sidebar collapsed={collapsed} onCollapse={setCollapsed} user={user} onLogout={() => { clearSession(); setUser(null); }} />
        <div className="app-content" id="main-content">
          <Navbar user={user} />
          <Routes>
            <Route path="/dashboard" element={<Dashboard />} />
            <Route path="/workloads" element={<Workloads />} />
            <Route path="/submit" element={<SubmitWorkload />} />
            <Route path="/reports" element={<Reports />} />
            <Route path="/settings" element={<Settings />} />
            <Route path="/profile" element={<Profile user={user} />} />
            <Route path="*" element={<Navigate to="/dashboard" replace />} />
          </Routes>
        </div>
      </div>
    </ProtectedLayout>
  );

  return (
    <BrowserRouter>
      <Routes>
        <Route path="/login" element={isCheckingSession
          ? <SessionLoading />
          : user ? <Navigate to="/dashboard" replace /> : <Auth mode="login" onAuthenticated={setUser} />} />
        <Route path="/signup" element={isCheckingSession
          ? <SessionLoading />
          : user ? <Navigate to="/dashboard" replace /> : <Auth mode="signup" onAuthenticated={setUser} />} />
        <Route path="/" element={<Navigate to={user ? '/dashboard' : '/login'} replace />} />
        <Route path="*" element={protectedLayout} />
      </Routes>
    </BrowserRouter>
  );
}

function SessionLoading() {
  return <main className="empty-state" role="status">Checking your sign-in…</main>;
}

function ProtectedLayout({ user, isCheckingSession, children }) {
  if (isCheckingSession) return <SessionLoading />;
  if (user) return children;
  return <Navigate to="/login" replace state={{ from: window.location.pathname + window.location.search + window.location.hash }} />;
}
