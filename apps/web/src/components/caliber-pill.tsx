import { Link } from "@tanstack/react-router";
import { Info } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";

/**
 * Compact header caliber capsule (UX-1 / UX-2): collapses repetitive multi-line
 * disclaimer walls into a keyboard-accessible click/Escape popover.
 */
export function CaliberPill({ text, label = "口径" }: { text: string; label?: string }) {
	const [open, setOpen] = useState(false);
	const containerRef = useRef<HTMLDivElement>(null);
	const triggerRef = useRef<HTMLButtonElement>(null);
	const panelId = useId();

	useEffect(() => {
		if (!open) return;
		function onKeyDown(event: KeyboardEvent) {
			if (event.key === "Escape" && !event.defaultPrevented) {
				event.preventDefault();
				setOpen(false);
				triggerRef.current?.focus();
			}
		}
		function onPointerDown(event: MouseEvent) {
			if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
				setOpen(false);
			}
		}
		document.addEventListener("keydown", onKeyDown);
		document.addEventListener("mousedown", onPointerDown);
		return () => {
			document.removeEventListener("keydown", onKeyDown);
			document.removeEventListener("mousedown", onPointerDown);
		};
	}, [open]);

	return (
		<div ref={containerRef} className="relative inline-flex items-center">
			<button
				ref={triggerRef}
				type="button"
				data-testid="caliber-pill"
				aria-expanded={open}
				aria-controls={panelId}
				onClick={() => setOpen((prev) => !prev)}
				className="inline-flex items-center gap-1 rounded-full border border-border bg-surface-2 px-2 py-0.5 text-xs text-muted-foreground hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring"
			>
				<Info className="size-3" aria-hidden="true" />
				<span>{label}</span>
			</button>
			{open ? (
				<section
					id={panelId}
					aria-label="口径说明"
					className="absolute top-full left-0 z-40 mt-1.5 w-80 max-w-[calc(100vw-2rem)] rounded-md border border-border bg-popover p-3 text-xs leading-relaxed text-popover-foreground shadow-sm"
				>
					<p>{text}</p>
					<Link
						to="/glossary"
						onClick={() => setOpen(false)}
						className="mt-2 inline-block text-info underline-offset-2 hover:underline"
					>
						查看完整指标词典 →
					</Link>
				</section>
			) : null}
		</div>
	);
}
