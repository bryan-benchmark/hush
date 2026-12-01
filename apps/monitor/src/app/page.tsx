import Link from "next/link";

export default function Home() {
  return (
    <main className="shell identity-shell">
      <div className="atmosphere" aria-hidden="true" />
      <header className="top">
        <p className="tag">OHush</p>
        <h1 className="identity-ask">The lab records the television. The morning queue is what still disagrees.</h1>
      </header>
      <nav className="identity-choices" aria-label="Lab">
        <Link href="/dashboard">Dashboard</Link>
        <p className="identity-note">How many tapes are labeled, and how many are still waiting.</p>
        <Link href="/schedule">Schedule</Link>
        <p className="identity-note">What the two players are supposed to be on, half hour by half hour.</p>
        <Link href="/verdict">Verdict</Link>
        <p className="identity-note">Hear the stretch, see the frames, and mark keep, mute, or drop. Everyone shares the same list.</p>
        <Link href="/farm">Farm</Link>
        <p className="identity-note">The labeling desk. Same password as the schedule and the verdict.</p>
      </nav>
    </main>
  );
}
