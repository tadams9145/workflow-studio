import { ReactFlowProvider } from "@xyflow/react";
import { StudioShell } from "./StudioShell";

export default function App() {
  return (
    <ReactFlowProvider>
      <StudioShell />
    </ReactFlowProvider>
  );
}
