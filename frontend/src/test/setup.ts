import "@testing-library/jest-dom/vitest";
import { afterEach } from "vitest";

afterEach(() => {
  try {
    window.localStorage.clear();
  } catch {
    /* noop */
  }
});

if (typeof URL.createObjectURL !== "function") {
  URL.createObjectURL = () => "blob:http://127.0.0.1:5173/default-blob";
}
if (typeof URL.revokeObjectURL !== "function") {
  URL.revokeObjectURL = () => {};
}
if (typeof window !== "undefined") {
  // jsdom's built-in window.scrollTo throws "Not implemented"; replace with a no-op for tests.
  window.scrollTo = () => {};
}
