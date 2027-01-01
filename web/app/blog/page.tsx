import Link from "next/link";
import { notFound } from "next/navigation";
import { blog } from "@/lib/content";

// The posts and the chosen content system can change without a new build.
export const dynamic = "force-dynamic";

export const metadata = { title: "Blog" };

export default async function Blog() {
  const content = await blog();
  if (!content) notFound();
  const posts = await content.list();
  return (
    <div className="mx-auto max-w-6xl px-4 py-10">
      <h1>Blog</h1>
      {posts.length === 0 && <p className="mt-4">No posts yet.</p>}
      <ul className="list mt-6 max-w-2xl">
        {posts.map((post) => (
          <li key={post.slug} className="flex min-h-11 items-center justify-between gap-3 px-3 py-2 text-sm">
            <Link href={`/blog/${encodeURIComponent(post.slug)}`} className="min-w-0 font-medium break-words hover:underline">
              {post.title}
            </Link>
            {post.date && <span className="shrink-0 text-xs text-muted tabular-nums">{post.date.slice(0, 10)}</span>}
          </li>
        ))}
      </ul>
    </div>
  );
}
