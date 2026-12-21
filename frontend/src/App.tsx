import { Navigate, Route, Routes } from "react-router-dom";
import ChatPage from "./pages/ChatPage";
import OpsPage from "./pages/OpsPage";

export default function App() {
  return (
    <Routes>
      <Route path="/" element={<Navigate to="/ops" replace />} />
      <Route path="/ops" element={<OpsPage />} />
      <Route path="/chat/:awb" element={<ChatPage />} />
      <Route path="*" element={<Navigate to="/ops" replace />} />
    </Routes>
  );
}
