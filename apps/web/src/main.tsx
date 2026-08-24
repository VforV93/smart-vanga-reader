import React from "react";
import ReactDOM from "react-dom/client";
import { RouterProvider, createBrowserRouter } from "react-router-dom";

import { ErrorBoundary, RouteErrorBoundary } from "@/components/error-boundary";
import { initAnalytics } from "@/lib/analytics";
import { HomePage } from "@/routes/home";
import { ReaderPage } from "@/routes/read";
import { TutorialPage } from "@/routes/tutorial";

import "./index.css";

const router = createBrowserRouter([
  {
    path: "/",
    element: <HomePage />,
    errorElement: <RouteErrorBoundary />,
  },
  {
    path: "/read/:jobId",
    element: <ReaderPage />,
    errorElement: <RouteErrorBoundary />,
  },
  {
    path: "/tutorial",
    element: <TutorialPage />,
    errorElement: <RouteErrorBoundary />,
  },
]);

initAnalytics();

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <ErrorBoundary>
      <RouterProvider router={router} />
    </ErrorBoundary>
  </React.StrictMode>
);
