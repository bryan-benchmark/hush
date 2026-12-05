import type { Metadata } from "next";
import { WaitlistForm } from "@/components/WaitlistForm";
import { HearDemo } from "@/components/site/HearDemo";
import "./site.css";

export const metadata: Metadata = {
  title: "OHush — Tell commercials to hush",
  description:
    "OHush is designed to automatically quiet TV commercials and bring the sound back when your show returns. The picture stays. Coming soon.",
  openGraph: {
    title: "OHush — Tell commercials to hush",
    description:
      "A little device, still in the making, designed to quiet television commercials and bring your show back. Your home. Your sound.",
    url: "https://ohush.co",
    siteName: "OHush",
    type: "website",
  },
};

const questions: { q: string; a: string }[] = [
  {
    q: "Does it automatically detect commercials?",
    a: "That is the product we are building. OHush is meant to notice a commercial and quiet it without you fetching the remote. It is not a finished product, and we are not claiming it already does this reliably in your house.",
  },
  {
    q: "Does it remove the picture?",
    a: "No. The picture stays on the television. OHush is about what comes out of the speakers.",
  },
  {
    q: "Which televisions and speakers work with it?",
    a: "The prototype listens to a television's optical audio output and plays through a separate speaker. We do not have a finished list of televisions, soundbars, or cables. If your TV has an optical out, you are the setup we are designing around.",
  },
  {
    q: "Does it work with live sports?",
    a: "Live sports are the first room we care about. Commercials come often, and you cannot skip them. We have not published a claim that every game is handled.",
  },
  {
    q: "Which streaming services are supported?",
    a: "The prototype listens to whatever the television is already playing. We do not have a public compatibility list, and we are not partnered with a streaming service.",
  },
  {
    q: "Does my phone need to stay nearby?",
    a: "A phone app is part of the plan. The prototype runs on a computer in the room. We will not promise a phone-only setup until that product exists.",
  },
  {
    q: "Does it require internet?",
    a: "Not settled for something you can buy. The prototype listens on the machine in the room.",
  },
  {
    q: "What happens if it misses a commercial?",
    a: "You hear the commercial. We would rather miss an ad than cut into the show.",
  },
  {
    q: "What happens if it quiets the show by mistake?",
    a: "That is the failure we treat as worse than a missed ad. You should be able to bring the show back. The finished control for that is not something you can buy yet.",
  },
  {
    q: "Can I override it?",
    a: "The prototype can be switched by hand. A simple override is part of the product we are designing.",
  },
  {
    q: "Can I play my own music?",
    a: "The prototype can play silence, rain, or a quieter sound we made. A personal streaming library is not a promise.",
  },
  {
    q: "How much will it cost?",
    a: "We have not set a price. Early access is an email. No payment.",
  },
  {
    q: "When will it be available?",
    a: "We do not have a date. We will write when there is something real to try.",
  },
  {
    q: "Is any audio recorded or transmitted?",
    a: "The research prototype records television audio so we can test detection. Those recordings are private. A privacy policy for a product you own at home is not written yet. We will not pretend those are the same thing.",
  },
];

export default function Home() {
  const jsonLd = {
    "@context": "https://schema.org",
    "@type": "Organization",
    name: "OHush",
    url: "https://ohush.co",
    slogan: "Your home. Your sound.",
    description:
      "OHush is designing a way to quiet television commercials and choose what plays in their place. The picture stays on the screen.",
  };

  return (
    <main className="site-home" id="top">
      <script type="application/ld+json" dangerouslySetInnerHTML={{ __html: JSON.stringify(jsonLd) }} />
      <a className="site-skip" href="#early">
        Skip to early access
      </a>
      <div className="site-wrap">
        <header className="site-bar">
          <a className="site-logo" href="#top" aria-label="OHush">
            <img className="site-logo-face" src="/brand/ohush-icon-color.svg" alt="" width="58" height="61" />
            <img className="site-logo-hush" src="/brand/ohush-hush-ink.svg" alt="OHush" width="92" height="34" />
          </a>
          <nav className="site-nav" aria-label="On this page">
            <a href="#hear">Hear it</a>
            <a href="#how">How it works</a>
            <a href="#questions">Questions</a>
          </nav>
          <a className="site-button site-button-small" href="#early">
            Get early access
          </a>
        </header>

        <section className="site-hero">
          <div className="site-hero-copy">
            <h1>Tell commercials to hush.</h1>
            <p className="site-lede">
              Meet OHush. A little device designed to automatically quiet TV commercials and bring the sound back
              when your show returns.
            </p>
            <div className="site-hero-actions" id="early">
              <WaitlistForm id="early-form" />
              <p className="site-fine">Coming soon. No payment required.</p>
              <a className="site-link" href="#hear">
                See how it works
              </a>
            </div>
          </div>
          <figure className="site-hero-figure">
            <img src="/brand/ohush-icon-color.svg" alt="" width="280" height="296" />
            <figcaption>Same TV. Same show. Your sound.</figcaption>
          </figure>
        </section>

        <section className="site-problem" aria-labelledby="problem-title">
          <h2 id="problem-title">
            You turned on the game.
            <span>Not a car dealership commercial.</span>
          </h2>
          <p>
            The shouting. The jingles. The same ads over and over. Somehow, they become the soundtrack to your
            entire house.
          </p>
          <p className="site-aside">We thought that was a little ridiculous, too.</p>
        </section>

        <section className="site-section" id="hear" aria-labelledby="hear-title">
          <h2 id="hear-title">Hear the difference.</h2>
          <HearDemo />
          <p className="site-mid">
            <a className="site-button" href="#early">
              Get early access
            </a>
            <span>Coming soon. No payment required.</span>
          </p>
        </section>

        <section className="site-section" id="how" aria-labelledby="how-title">
          <h2 id="how-title">Small box. Big difference.</h2>
          <ol className="site-steps">
            <li>
              <span>01</span>
              <h3>Connect it.</h3>
              <p>
                The prototype takes the television&apos;s optical audio and plays it on a separate speaker. The
                picture stays on the screen.
              </p>
            </li>
            <li>
              <span>02</span>
              <h3>Make it yours.</h3>
              <p>Choose silence, rain, or a quieter sound for the break.</p>
            </li>
            <li>
              <span>03</span>
              <h3>Forget about it.</h3>
              <p>OHush is designed to handle the commercial and bring the show back. That part is still being built.</p>
            </li>
          </ol>
          <figure className="site-path">
            <svg viewBox="0 0 760 168" role="img" aria-labelledby="path-title path-desc">
              <title id="path-title">Television audio path</title>
              <desc id="path-desc">
                Optical audio leaves the television, passes through OHush, and continues to your speakers. The
                picture stays on the television.
              </desc>
              <g fill="none" stroke="#1c1424" strokeWidth="1.5">
                <rect x="24" y="28" width="150" height="78" rx="4" />
                <rect x="306" y="40" width="148" height="54" rx="4" />
                <rect x="586" y="54" width="150" height="26" rx="3" />
              </g>
              <path d="M174 67 H306 M454 67 H586" stroke="#3b1655" strokeWidth="2" />
              <text x="99" y="74" textAnchor="middle" fill="#1c1424" fontSize="16">
                TV
              </text>
              <text x="380" y="74" textAnchor="middle" fill="#1c1424" fontSize="16">
                OHush
              </text>
              <text x="661" y="72" textAnchor="middle" fill="#1c1424" fontSize="15">
                Speakers
              </text>
              <text x="99" y="140" textAnchor="middle" fill="#4a453c" fontSize="14">
                Picture stays
              </text>
              <text x="240" y="140" textAnchor="middle" fill="#4a453c" fontSize="14">
                Optical audio
              </text>
              <text x="520" y="140" textAnchor="middle" fill="#4a453c" fontSize="14">
                Your sound
              </text>
            </svg>
            <figcaption>The path we are building. Not a photograph of a finished product.</figcaption>
          </figure>
        </section>

        <section className="site-section" aria-labelledby="life-title">
          <h2 id="life-title" className="site-sr">
            Life with OHush
          </h2>
          <div className="site-stories">
            <article>
              <h3>Game day. Not ad day.</h3>
              <p>Hear the game you came to watch. A quieter commercial break is the idea.</p>
            </article>
            <article>
              <h3>Less advertising in little ears.</h3>
              <p>Watching television does not have to fill the house with commercial audio. The picture of the ad can stay.</p>
            </article>
            <article>
              <h3>The break you actually wanted.</h3>
              <p>A little music. A little conversation. A little peace and quiet.</p>
            </article>
            <article>
              <h3>Put the remote down.</h3>
              <p>The point of the box is that you stop running back into the room to turn the sound down.</p>
            </article>
          </div>
        </section>

        <section className="site-section site-section-sage" aria-labelledby="break-title">
          <div className="site-wrap-inner">
            <h2 id="break-title">
              Commercial break?
              <span>Make it your break.</span>
            </h2>
            <ul className="site-modes">
              <li>
                <h3>Sweet silence</h3>
                <p>The commercial can take a break, too.</p>
              </li>
              <li>
                <h3>Rain</h3>
                <p>A steady sound, instead of a jingle.</p>
              </li>
              <li>
                <h3>A quieter song</h3>
                <p>Something we made. Not your streaming library. Not yet.</p>
              </li>
            </ul>
            <p className="site-fine">These are sounds the prototype can play. Personal music is still a plan.</p>
          </div>
        </section>

        <section className="site-section" aria-labelledby="score-title">
          <h2 id="score-title">The score has two numbers.</h2>
          <p className="site-lede site-lede-narrow">
            When we publish a result, it will say how much commercial audio went quiet, and how much of the show we
            touched by mistake. We will publish both, or we will not publish a score.
          </p>
          <ul className="site-score">
            <li>
              <span>Commercial audio quieted</span>
              <strong>Not published</strong>
            </li>
            <li>
              <span>Show audio interrupted</span>
              <strong>Not published</strong>
            </li>
          </ul>
          <p className="site-fine">A lab recording is not the performance of a product you can buy.</p>
        </section>
      </div>

      <section className="site-philosophy" aria-labelledby="philosophy-title">
        <div className="site-wrap">
          <h2 id="philosophy-title">
            It&apos;s your living room.
            <span>Act like it.</span>
          </h2>
          <p>
            We believe you should decide what comes out of the speakers in your own home. Not an advertiser. Not a
            television network. You.
          </p>
          <p>That&apos;s the idea behind OHush.</p>
          <p className="site-philosophy-note">
            Your home. Your sound. The software is not public yet. When it is, it will have its own page. You do not
            need to read code to want a quieter house.
          </p>
        </div>
      </section>

      <div className="site-wrap">
        <section className="site-section" id="questions" aria-labelledby="faq-title">
          <h2 id="faq-title">Questions, answered plainly.</h2>
          <div className="site-faq">
            {questions.map((item) => (
              <details key={item.q}>
                <summary>{item.q}</summary>
                <p>{item.a}</p>
              </details>
            ))}
          </div>
        </section>

        <section className="site-close" aria-labelledby="close-title">
          <h2 id="close-title">
            Less noise.
            <span>More life.</span>
          </h2>
          <p>Be among the first to bring OHush home.</p>
          <WaitlistForm id="early-close" />
          <p className="site-fine">Product and launch updates. No unnecessary noise in your inbox, either.</p>
        </section>

        <footer className="site-foot">
          <div>
            <span className="site-logo site-logo-small">
              <img className="site-logo-face" src="/brand/ohush-icon-color.svg" alt="" width="42" height="44" />
              <img className="site-logo-hush" src="/brand/ohush-hush-ink.svg" alt="OHush" width="72" height="24" />
            </span>
            <p>Designed to quiet the commercial and keep the show.</p>
          </div>
          <nav aria-label="Footer">
            <a href="#hear">Hear it</a>
            <a href="#how">How it works</a>
            <a href="#questions">Questions</a>
            <a href="#early">Get early access</a>
          </nav>
          <p className="site-foot-note">
            The show stays.
            <span>© 2026 OHush</span>
          </p>
        </footer>
      </div>
    </main>
  );
}
