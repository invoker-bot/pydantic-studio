import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import App from "./App";
import { OperationCoordinatorProvider } from "./api/operationCoordinator";
import "./styles/globals.css";

const queryClient = new QueryClient();

const root = document.getElementById("root");
if (!root) {
  throw new Error("Missing <div id='root'> in index.html");
}

createRoot(root).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <OperationCoordinatorProvider>
        <App />
      </OperationCoordinatorProvider>
    </QueryClientProvider>
  </StrictMode>,
);
