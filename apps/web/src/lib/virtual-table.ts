import { observeElementRect, type VirtualizerOptions } from "@tanstack/react-virtual";

type RectObserver = NonNullable<VirtualizerOptions<HTMLDivElement, Element>["observeElementRect"]>;

const observerCache = new Map<string, RectObserver>();

/**
 * Wrap `@tanstack/react-virtual`'s rect observer so jsdom/headless zero-height
 * containers fall back to a deterministic viewport height while real browsers
 * continue using actual `ResizeObserver` measurements.
 *
 * Cached by dimensions so the observer reference stays stable across renders.
 */
export function observeVirtualRect(fallbackHeight = 640, fallbackWidth = 1200): RectObserver {
	const key = `${fallbackWidth}x${fallbackHeight}`;
	const cached = observerCache.get(key);
	if (cached) return cached;
	const observer: RectObserver = (instance, cb) => {
		const el = instance.scrollElement;
		const cleanup = observeElementRect(instance, (rect) => {
			if (rect.height > 0) {
				cb(rect);
				return;
			}
			cb({
				width: rect.width > 0 ? rect.width : fallbackWidth,
				height: el && el.clientHeight > 0 ? el.clientHeight : fallbackHeight,
			});
		});
		if (el && el.getBoundingClientRect().height <= 0) {
			cb({ width: el.clientWidth > 0 ? el.clientWidth : fallbackWidth, height: fallbackHeight });
		}
		return cleanup;
	};
	observerCache.set(key, observer);
	return observer;
}
