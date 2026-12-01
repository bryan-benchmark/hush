import Link from "next/link";

export default function Home() {
  return (
    <main className="front-door">
      <style>{`
        .front-door { max-width: 640px; margin: 0 auto; padding: 48px 20px 80px; color: #14212b; background: #f4f7f8; min-height: 100vh; font: 18px/1.45 "Segoe UI", sans-serif; }
        .front-door h1 { font-size: 36px; line-height: 1.15; margin: 0 0 12px; }
        .front-door .lead { margin: 0 0 28px; }
        .front-door a.door { display: block; margin-top: 22px; font-size: 22px; font-weight: 700; color: #14212b; }
        .front-door p.note { margin: 4px 0 0; color: #5a6b78; }
      `}</style>
      <p>OHush</p>
      <h1>The lab records television.</h1>
      <p className="lead">Pick a page. The password comes after you choose.</p>
      <Link className="door" href="/verdict">
        Verdict
      </Link>
      <p className="note">Mark each frame Show, Ad, or Drop.</p>
      <Link className="door" href="/dashboard">
        Desk
      </Link>
      <p className="note">See what the lab is labeling right now.</p>
      <Link className="door" href="/schedule">
        Schedule
      </Link>
      <p className="note">See what the two players are on. Nothing on this page changes the schedule.</p>
    </main>
  );
}
