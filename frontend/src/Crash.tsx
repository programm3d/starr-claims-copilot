import { Component, type ReactNode } from "react";

/** Without this, one unexpected value leaves an empty white page. */
export class Crash extends Component<{ children: ReactNode }, { broken: boolean }> {
  override state = { broken: false };

  static getDerivedStateFromError() {
    return { broken: true };
  }

  override render() {
    if (!this.state.broken) return this.props.children;
    return (
      <main className="crash" role="alert">
        <h1>This page could not be shown</h1>
        <p>Nothing was lost or changed. Load the page again, or go back to the queue.</p>
        <p>
          <a href="/">Go to the queue</a>
        </p>
      </main>
    );
  }
}
