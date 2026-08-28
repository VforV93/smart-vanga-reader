import React from "react";
import ReactDOM from "react-dom/client";
import { RouterProvider, createBrowserRouter } from "react-router-dom";

import { ErrorBoundary, RouteErrorBoundary } from "@/components/error-boundary";
import { initAnalytics } from "@/lib/analytics";
import { HomePage } from "@/routes/home";
import { LibraryPage } from "@/routes/library";
import { ReaderPage } from "@/routes/read";
import { SeriesPage } from "@/routes/series";
import { TutorialPage } from "@/routes/tutorial";

import "./index.css";

const router = createBrowserRouter([
  {
    path: "/",
    element: <HomePage />,
    errorElement: <RouteErrorBoundary />,
  },
  {
    path: "/library",
    element: <LibraryPage />,
    errorElement: <RouteErrorBoundary />,
  },
  {
    path: "/library/:sourceId/:seriesKey",
    element: <SeriesPage />,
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
