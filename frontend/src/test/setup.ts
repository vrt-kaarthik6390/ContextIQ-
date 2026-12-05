import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

afterEach(() => {
  cleanup();
});

class ResizeObserverMock {
  observe() {}
  unobserve() {}
  disconnect() {}
}

globalThis.ResizeObserver = ResizeObserverMock as unknown as typeof ResizeObserver;

// Ensure @tanstack/react-virtual sees non-zero scrollport dimensions in jsdom
Object.defineProperty(HTMLElement.prototype, "offsetHeight", {
  configurable: true,
  value: 400,
});
Object.defineProperty(HTMLElement.prototype, "clientHeight", {
  configurable: true,
  value: 400,
});
Object.defineProperty(HTMLElement.prototype, "offsetWidth", {
  configurable: true,
  value: 900,
});
Object.defineProperty(HTMLElement.prototype, "clientWidth", {
  configurable: true,
  value: 900,
});

Element.prototype.getBoundingClientRect = function getBoundingClientRect() {
  return {
    width: 900,
    height: 400,
    top: 0,
    left: 0,
    bottom: 400,
    right: 900,
    x: 0,
    y: 0,
    toJSON: () => ({}),
  };
};
