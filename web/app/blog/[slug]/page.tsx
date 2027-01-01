import { notFound } from "next/navigation";
import { blog } from "@/lib/content";

export const dynamic = "force-dynamic";

export default async function Post({ params }: { params: Promise<{ slug: string }> }) {
  const content = await blog();
  const post = content && (await content.read(decodeURIComponent((await params).slug)));
  if (!post) notFound();
  return (
    <article className="mx-auto max-w-2xl px-4 py-10">
      <title>{post.title}</title>
      <h1>{post.title}</h1>
      {post.date && <p className="mt-2 text-xs text-muted tabular-nums">{post.date.slice(0, 10)}</p>}
      {/* Sanitised in lib/content.ts. */}
      <div className="article mt-6 max-w-prose" dangerouslySetInnerHTML={{ __html: post.html }} />
    </article>
  );
}
