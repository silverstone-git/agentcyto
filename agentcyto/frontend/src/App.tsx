import { BrowserRouter, Routes, Route } from 'react-router-dom'
import { PREFIX } from './lib/prefix'
import Shell from './components/layout/Shell'
import ChatPage from './pages/ChatPage'
import StatusPage from './pages/StatusPage'
import AdminPage from './pages/AdminPage'
import HandoutPrintPage from './pages/HandoutPrintPage'

function App() {
  return (
    <BrowserRouter basename={PREFIX || '/'}>
      <Routes>
        {/* Bare printable page (no app chrome) for "Save as PDF". */}
        <Route path="/admin/handouts/:id/print" element={<HandoutPrintPage />} />
        <Route
          path="*"
          element={
            <Shell>
              <Routes>
                <Route path="/chat" element={<ChatPage />} />
                <Route path="/status" element={<StatusPage />} />
                <Route path="/admin" element={<AdminPage />} />
                <Route path="/" element={<ChatPage />} />
              </Routes>
            </Shell>
          }
        />
      </Routes>
    </BrowserRouter>
  )
}

export default App
