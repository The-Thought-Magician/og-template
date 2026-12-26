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
      <ul className="mt-6 flex max-w-prose flex-col gap-4">
        {posts.map((post) => (
          <li key={post.slug}>
            <Link href={`/blog/${encodeURIComponent(post.slug)}`} className="link">
              {post.title}
            </Link>
            {post.date && <p className="text-sm text-muted">{post.date.slice(0, 10)}</p>}
          </li>
        ))}
      </ul>
    </div>
  );
}
