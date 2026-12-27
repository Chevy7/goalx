import { useNavigate, useSearch } from "@tanstack/react-router";
import { useEffect, useMemo, useState } from "react";
import { AppShell } from "../components/app-shell";
import { EmptyState } from "../components/empty-state";
import { Badge } from "../components/ui/badge";
import { filterGlossary, GLOSSARY, type GlossaryEntry } from "../lib/glossary";
import { TABULAR_NUMS } from "../lib/ui";

/**
 * 词典页（WC-01）：双向同步 URL `?q=` 检索参数，完整收录 v3 核心口径词条。
 * 每张词条卡均包含：词条名 + 判读方向徽章 + 定义 + 别名 + 数字实例 + 口径警示。
 */
function GlossaryCard({ entry }: { entry: GlossaryEntry }) {
	return (
		<article
			className="flex h-full flex-col gap-2 rounded-lg border border-border bg-card p-4"
			data-testid={`glossary-card-${entry.id}`}
		>
			<div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1">
				<h3 className="text-sm font-medium">{entry.term}</h3>
				<Badge variant="outline" className="h-auto items-start whitespace-normal border-transparent bg-muted py-1">
					判读方向 · {entry.direction}
				</Badge>
			</div>
			<p className="text-sm leading-relaxed">{entry.definition}</p>
			{entry.aliases.length > 0 ? (
				<p className="text-xs text-muted-foreground">别名：{entry.aliases.join(" / ")}</p>
			) : null}
			<p className="text-xs leading-relaxed text-muted-foreground">
				<span className="font-medium text-foreground">例：</span>
				{entry.example}
			</p>
			<p className="mt-auto rounded-md bg-warning/10 px-2.5 py-1.5 text-xs leading-relaxed text-foreground">
				<span className="font-medium">注意</span> · {entry.caution}
			</p>
		</article>
	);
}

export function GlossaryPage() {
	const search = useSearch({ from: "/glossary" });
	const navigate = useNavigate();
	const [query, setQuery] = useState(search.q ?? "");

	useEffect(() => {
		setQuery(search.q ?? "");
	}, [search.q]);

	function updateQuery(nextValue: string) {
		setQuery(nextValue);
		const trimmed = nextValue.trim();
		void navigate({
			to: "/glossary",
			search: trimmed ? { q: trimmed } : {},
			replace: true,
		});
	}

	const results = useMemo(() => filterGlossary(query), [query]);

	return (
		<AppShell title="词典">
			<div className="pb-4">
				<header className="mb-5">
					<p className={`text-sm text-muted-foreground ${TABULAR_NUMS}`}>
						核心指标口径与判读方向（共 {GLOSSARY.length} 条）。各页带虚线下划线的指标名，悬停或聚焦即可就地查看定义。
					</p>
				</header>

				<div className="mb-4">
					<label htmlFor="glossary-search" className="flex flex-col gap-1 text-xs text-muted-foreground">
						检索词条
						<input
							id="glossary-search"
							type="search"
							data-testid="glossary-search"
							placeholder="如：EV_lower、CLV、计税组、荷兰赌、胆拖…"
							className="max-w-md rounded-md border border-input bg-background px-3 py-2 text-sm text-foreground outline-none focus-visible:ring-[3px] focus-visible:ring-ring/50"
							value={query}
							onChange={(event) => updateQuery(event.target.value)}
						/>
					</label>
				</div>

				{results.length === 0 ? (
					<EmptyState
						variant="no-data"
						message={`没有匹配"${query.trim()}"的词条。`}
						hint="换个更短的关键词（指标名、别名或定义里的词），或清空检索看全部词条。"
						action={{ label: "清空检索", onClick: () => updateQuery("") }}
					/>
				) : (
					<ul className="grid gap-3 md:grid-cols-2" data-testid="glossary-list">
						{results.map((entry) => (
							<li key={entry.id} className="list-none">
								<GlossaryCard entry={entry} />
							</li>
						))}
					</ul>
				)}
			</div>
		</AppShell>
	);
}
