import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { AdminPage } from "./AdminPage";
import { StudyPage } from "./StudyPage";
import "./styles.css";

function App() {
  const path = window.location.pathname;
  const m = path.match(/^\/study\/([A-Za-z0-9_\-]+)\/?$/);
  if (m) return <StudyPage studyId={m[1]} />;
  if (path.startsWith("/admin")) return <AdminPage />;
  return (
    <main className="page narrow">
      <h1>Pedestrian simulation study</h1>
      <section className="card"><p>Please open the study link you were given (it looks like <code>/study/&lt;study-id&gt;</code>).</p></section>
    </main>
  );
}

createRoot(document.getElementById("root")!).render(<StrictMode><App /></StrictMode>);
