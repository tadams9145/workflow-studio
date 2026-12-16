import { createRoot } from "react-dom/client";
import App from "./App";
import "./styles.css";
import { retrySignIn, startBrowserTokenSession } from "./token-sign-in";
import { applyThemeChoice, browserStore, readThemeChoice } from "./theme";

// Apply a stored theme before React renders. The empty page may show the dark background for
// the moment before this module runs; the Content Security Policy rules out an inline script.
applyThemeChoice(document.documentElement, readThemeChoice(browserStore()));

const root = createRoot(document.getElementById("root")!);

// In token mode the page signs the person in before the Studio starts; every API call then
// carries the token. In local and header sign-in this does nothing.
void startBrowserTokenSession().then((state) => {
  if (state === "local" || state === "ready") {
    root.render(<App />);
  } else if (state === "refused") {
    root.render(
      <main className="loading-page">
        <h1>Sign-in did not complete</h1>
        <p>The sign-in that returned here was not the one this browser started.</p>
        <button type="button" onClick={() => void retrySignIn()}>
          Sign in again
        </button>
      </main>,
    );
  }
});
