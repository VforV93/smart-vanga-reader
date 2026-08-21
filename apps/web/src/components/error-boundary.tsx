import { AlertTriangle } from "lucide-react";
import { Component, useEffect, type ReactNode } from "react";
import { useRouteError } from "react-router-dom";

import { Button } from "@/components/ui/button";
import { captureException } from "@/lib/analytics";

/**
 * What a caught error looks like to the user.
 *
 * There is no "try again" here, because at this level there is no honest
 * one: the state that produced the error is still in memory, so reload
 * is the only recovery that actually clears it.
 */
function ErrorFallback() {
  return (
    <div className="grid min-h-full place-items-center px-4 py-16">
      <div className="w-full max-w-md space-y-4 rounded-lg border border-destructive/40 bg-destructive/5 p-6 text-center">
        <AlertTriangle className="mx-auto h-6 w-6 text-destructive" />
        <div className="space-y-1">
          <p className="text-sm font-medium">Something went wrong</p>
          <p className="text-sm text-muted-foreground">
            The page hit an error it couldn’t recover from. Reloading
            usually clears it.
          </p>
        </div>
        <Button onClick={() => window.location.reload()}>Reload</Button>
      </div>
    </div>
  );
}

interface ErrorBoundaryProps {
  children: ReactNode;
}

interface ErrorBoundaryState {
  failed: boolean;
}

/**
 * Outermost boundary, around the router itself.
 *
 * It catches what is left over once the routes have their own handler:
 * a failure in `RouterProvider` or above it. Errors thrown *inside* a
 * route never reach here — see {@link RouteErrorBoundary}.
 */
export class ErrorBoundary extends Component<
  ErrorBoundaryProps,
  ErrorBoundaryState
> {
  state: ErrorBoundaryState = { failed: false };

  static getDerivedStateFromError(): ErrorBoundaryState {
    return { failed: true };
  }

  componentDidCatch(error: Error): void {
    captureException(error);
  }

  render(): ReactNode {
    return this.state.failed ? <ErrorFallback /> : this.props.children;
  }
}

/**
 * Each route's `errorElement`, and the one that does the real work.
 *
 * A data router catches render errors in its own routes and renders
 * this instead — the class boundary above is never given the chance, so
 * without an `errorElement` a broken page would show react-router's
 * developer screen and report nothing.
 */
export function RouteErrorBoundary() {
  const error = useRouteError();
  useEffect(() => {
    captureException(error);
  }, [error]);
  return <ErrorFallback />;
}
