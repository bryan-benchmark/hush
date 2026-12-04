import type { Metadata } from "next";
import { WaitlistForm } from "@/components/WaitlistForm";

export const metadata: Metadata = {
  title: "OHush",
  description:
    "Tell Commercials: Hush! It's my living room. I control the audio.",
};

export default function Home() {
  return (
    <main className="site-home">
      <div className="site-frame">
        <header className="site-bar">
          <span className="site-logo">
            <img className="site-logo-face" src="/brand/ohush-icon-color.svg" alt="" />
            <img className="site-logo-hush" src="/brand/ohush-hush-ink.svg" alt="OHush" />
          </span>
          <nav className="site-nav" aria-label="On this page">
            <a href="#hear">How it works</a>
            <a href="#family">The family</a>
            <a href="#source">Open source</a>
          </nav>
          <a className="site-kicker" href="#waitlist">
            Join the waitlist
          </a>
        </header>

        <section className="site-stage">
          <div className="site-copy">
            <h1>
              <span className="site-title">Tell Commercials:</span>
              <span className="site-title">Hush!</span>
            </h1>
            <p className="site-claim">
              <span>It&apos;s my living room.</span>
              <span>I control the audio.</span>
            </p>
            <p className="site-lede">
              <span>The ads are so loud.</span>
              <span>It&apos;s distracting and ruins the atmosphere.</span>
            </p>
            <WaitlistForm id="waitlist" />
          </div>

          <aside className="site-cartoon" aria-hidden="true">
            <div className="site-room">
              <svg className="site-scene" viewBox="0 0 640 420">
                <defs>
                  <linearGradient id="roomSeat" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0" stopColor="#f3eef9" />
                    <stop offset="1" stopColor="#cbb6ef" />
                  </linearGradient>
                  <linearGradient id="roomBack" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0" stopColor="#e4d7f8" />
                    <stop offset="1" stopColor="#8d64d4" />
                  </linearGradient>
                  <linearGradient id="roomSky" x1="0" y1="0" x2="0" y2="1">
                    <stop offset="0" stopColor="#3a2158" />
                    <stop offset="1" stopColor="#1a1024" />
                  </linearGradient>
                  <clipPath id="roomScreen">
                    <rect x="404" y="62" width="188" height="106" rx="3" />
                  </clipPath>
                  <filter id="phoneShadow" x="-20%" y="-10%" width="140%" height="130%">
                    <feDropShadow dx="0" dy="16" stdDeviation="12" floodColor="#1c1424" floodOpacity="0.16" />
                  </filter>
                </defs>
                <g transform="translate(268 118) scale(0.56)" opacity="0.95">
                  <ellipse cx="320" cy="348" rx="230" ry="8" fill="rgba(28,20,36,0.06)" />
                  <rect x="78" y="300" width="8" height="18" rx="1.5" fill="#3b1655" />
                  <rect x="236" y="300" width="8" height="18" rx="1.5" fill="#3b1655" />
                  <rect x="64" y="288" width="194" height="14" rx="3" fill="#3b1655" />
                  <rect x="48" y="186" width="26" height="108" rx="8" fill="#c4b0f5" />
                  <rect x="248" y="186" width="26" height="108" rx="8" fill="#9a72d4" />
                  <rect x="70" y="156" width="182" height="86" rx="12" fill="url(#roomBack)" />
                  <rect x="70" y="224" width="182" height="68" rx="10" fill="url(#roomSeat)" />
                  <path d="M130 234v48M186 234v48" stroke="#7b4bc3" strokeWidth="1.25" opacity="0.35" />
                  <rect x="396" y="52" width="204" height="126" rx="8" fill="#1c1424" />
                  <g clipPath="url(#roomScreen)">
                    <rect x="404" y="62" width="188" height="106" fill="url(#roomSky)" />
                    <circle cx="552" cy="86" r="7" fill="#f4eef8" />
                    <path d="M404 128 L452 102 L508 126 L560 98 L592 118 V168 H404 Z" fill="#c4b0f5" />
                    <path d="M404 142 L468 122 L540 146 L592 130 V168 H404 Z" fill="#7b4bc3" />
                  </g>
                  <rect x="478" y="178" width="40" height="5" rx="1" fill="#1c1424" />
                  <path d="M498 183 v26" stroke="#3b1655" strokeWidth="2" />
                  <rect x="466" y="208" width="64" height="28" rx="5" fill="#f7f4fb" stroke="#3b1655" strokeWidth="1.5" />
                  <rect x="462" y="217" width="5" height="8" rx="1" fill="#3b1655" />
                  <rect x="529" y="217" width="5" height="8" rx="1" fill="#3b1655" />
                  <circle cx="486" cy="222" r="2" fill="#7b4bc3" />
                  <path d="M498 236 v22" stroke="#3b1655" strokeWidth="2" />
                  <rect x="408" y="256" width="180" height="18" rx="3" fill="#3b1655" />
                  <path d="M436 260 v10 M472 260 v10 M508 260 v10 M544 260 v10" stroke="rgba(244,238,248,0.35)" strokeWidth="1.25" />
                  <rect x="430" y="274" width="136" height="5" rx="1.5" fill="#2a1244" />
                </g>
                <g filter="url(#phoneShadow)">
                  <rect x="36" y="18" width="214" height="384" rx="36" fill="#1c1424" />
                  <rect x="48" y="32" width="190" height="356" rx="26" fill="#241433" />
                  <rect x="112" y="42" width="62" height="8" rx="4" fill="#1c1424" />
                  <text x="143" y="84" textAnchor="middle" fill="#f4eef8" fontSize="20" fontFamily="ui-sans-serif, system-ui, sans-serif">OHush</text>
                  <text x="143" y="106" textAnchor="middle" fill="#c4b0f5" fontSize="11" fontFamily="ui-sans-serif, system-ui, sans-serif" letterSpacing="1.4">COMMERCIALS</text>
                  <text x="78" y="148" textAnchor="middle" fill="rgba(244,238,248,0.45)" fontSize="13" fontFamily="ui-sans-serif, system-ui, sans-serif">Off</text>
                  <rect x="104" y="128" width="92" height="34" rx="17" fill="#7b4bc3" />
                  <circle cx="178" cy="145" r="13" fill="#f4eef8" />
                  <text x="214" y="148" textAnchor="middle" fill="#f4eef8" fontSize="13" fontFamily="ui-sans-serif, system-ui, sans-serif">On</text>
                  <rect x="64" y="172" width="158" height="36" rx="18" fill="none" stroke="#c4b0f5" strokeWidth="1.4" />
                  <path d="M78 184h3.2l3.6 3.2v5.6L81.2 196H78v-12zm8.2 1.4 4.6 4.6M90.8 185.4 86.2 190" fill="none" stroke="#f4eef8" strokeWidth="1.3" strokeLinecap="round" />
                  <text x="104" y="195" fill="#f4eef8" fontSize="14" fontFamily="ui-sans-serif, system-ui, sans-serif">Mute</text>
                  <rect x="64" y="214" width="158" height="36" rx="18" fill="#f4eef8" />
                  <g transform="translate(76 222) scale(0.8)">
                    <path fill="#1ED760" d="M12 0C5.4 0 0 5.4 0 12s5.4 12 12 12 12-5.4 12-12S18.66 0 12 0zm5.521 17.34c-.24.359-.66.48-1.021.24-2.82-1.74-6.36-2.101-10.561-1.141-.418.122-.779-.179-.899-.539-.12-.421.18-.78.54-.9 4.56-1.021 8.52-.6 11.64 1.32.42.18.479.659.301 1.02zm1.44-3.3c-.301.42-.841.6-1.262.3-3.239-1.98-8.159-2.58-11.939-1.38-.479.12-1.02-.12-1.14-.6-.12-.48.12-1.021.6-1.141C9.6 9.9 15 10.561 18.72 12.84c.361.181.54.78.241 1.2zm.12-3.36C15.24 8.4 8.82 8.16 5.16 9.301c-.6.179-1.2-.181-1.38-.721-.18-.601.18-1.2.72-1.381 4.26-1.26 11.28-1.02 15.721 1.621.539.3.719 1.02.419 1.56-.299.421-1.02.599-1.559.3z" />
                  </g>
                  <text x="104" y="237" fill="#1c1424" fontSize="14" fontFamily="ui-sans-serif, system-ui, sans-serif">Spotify</text>
                  <rect x="64" y="256" width="158" height="36" rx="18" fill="none" stroke="#c4b0f5" strokeWidth="1.4" />
                  <path fill="#f4eef8" d="M82 265c2.4 3.4 4 5.2 4 7.2a4 4 0 0 1-8 0c0-2 1.6-3.8 4-7.2zm10 4c1.8 2.6 3 4 3 5.4a3 3 0 0 1-6 0c0-1.4 1.2-2.8 3-5.4z" />
                  <text x="104" y="279" fill="#f4eef8" fontSize="14" fontFamily="ui-sans-serif, system-ui, sans-serif">Rain</text>
                  <rect x="64" y="298" width="158" height="36" rx="18" fill="none" stroke="#c4b0f5" strokeWidth="1.4" />
                  <path fill="#f4eef8" d="M76 312h2v6h-2zm3.2-3h2v12h-2zm3.2 2h2v8h-2zm3.2-4h2v16h-2z" />
                  <text x="104" y="321" fill="#f4eef8" fontSize="14" fontFamily="ui-sans-serif, system-ui, sans-serif">White noise</text>
                  <rect x="118" y="352" width="50" height="5" rx="2.5" fill="rgba(244,238,248,0.35)" />
                </g>
              </svg>
            </div>
          </aside>
        </section>

        <section className="site-block" id="hear">
          <h2>How it works.</h2>
          <p className="site-block-lead">
            <span>A tiny audio splitter</span>
            <span>you control with an app on your phone.</span>
          </p>
          <figure className="site-rig">
            <div className="site-rig-stage">
              <div className="site-rig-phone">
                <div className="site-rig-app">
                  <small>OHush</small>
                  <div className="site-switch" aria-hidden="true">
                    <span>Off</span>
                    <i />
                    <span>On</span>
                  </div>
                  <strong>
                    <svg viewBox="0 0 24 24" aria-hidden="true">
                      <path fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" d="M4 10v4h3.2L12 19V5L7.2 10H4zm9.2-.8 5.6 5.6M18.8 9.2l-5.6 5.6" />
                    </svg>
                    Mute
                  </strong>
                  <strong className="is-pick">
                    <img src="/brand/services/spotify.svg" alt="" />
                    Spotify
                  </strong>
                  <strong>
                    <svg viewBox="0 0 24 24" aria-hidden="true">
                      <path fill="currentColor" d="M8 2c2.6 3.6 4.2 5.4 4.2 7.6a4.2 4.2 0 0 1-8.4 0C3.8 7.4 5.4 5.6 8 2zm8.4 4.2c2 2.8 3.2 4.2 3.2 5.8a3.2 3.2 0 0 1-6.4 0c0-1.6 1.2-3 3.2-5.8z" />
                    </svg>
                    Rain
                  </strong>
                  <strong>
                    <svg viewBox="0 0 24 24" aria-hidden="true">
                      <path fill="currentColor" d="M3 10h2.2v4H3zm4-3h2.2v10H7zm4 2h2.2v6H11zm4-4h2.2v14H15zm4 3h2.2v8H19z" />
                    </svg>
                    White noise
                  </strong>
                </div>
              </div>
              <div className="site-rig-flow">
                <div className="site-rig-tv">
                  <div className="site-rig-screen" />
                  <i />
                  <span>TV</span>
                </div>
                <div className="site-rig-wire is-left" aria-hidden="true" />
                <div className="site-rig-split">
                  <b />
                  <span>OHush</span>
                  <small>tiny splitter</small>
                </div>
                <div className="site-rig-wire is-right" aria-hidden="true" />
                <div className="site-rig-bar">
                  <i />
                  <span>Soundbar</span>
                </div>
              </div>
            </div>
            <figcaption>
              <span>Set it up once.</span>
              <span>Commercial-free noise for life.</span>
            </figcaption>
          </figure>
        </section>

        <section className="site-block" id="family">
          <p className="site-eyebrow">The family</p>
          <h2>I don&apos;t want my kids seeing all of these commercials.</h2>
          <p className="site-family">
            <span>Hush helps my family</span>
            <span>hush out the noise.</span>
          </p>
        </section>

        <section className="site-block" id="source">
          <p className="site-eyebrow">Open source</p>
          <h2>You can see what it does.</h2>
          <p className="site-block-lead">
            OHush is open source. The software that hears a commercial, then mutes it or plays your
            Spotify, is public. The device in the house runs that same software.
          </p>
          <ul className="site-hands">
            <li>
              <span>01</span>
              <strong>Read it</strong>
              <p>The moment it decides a commercial has started is in the open. You do not have to take our word for it.</p>
            </li>
            <li>
              <span>02</span>
              <strong>Run it</strong>
              <p>The code on the device is the code you can run yourself. Mute, Spotify, and the return of the show.</p>
            </li>
            <li>
              <span>03</span>
              <strong>Change it</strong>
              <p>A different sound. A different rule for the break. It is yours to change.</p>
            </li>
          </ul>
        </section>
      </div>

      <section className="site-close">
        <p className="site-eyebrow">The list</p>
        <h2>
          Tell Commercials:
          <br />
          Hush!
        </h2>
        <p>Join the waitlist.</p>
        <WaitlistForm id="waitlist-close" />
      </section>

      <footer className="site-foot">
        <div className="site-foot-brand">
          <span className="site-logo site-logo-small">
            <img className="site-logo-face" src="/brand/ohush-icon-color.svg" alt="" />
            <img className="site-logo-hush" src="/brand/ohush-hush-ink.svg" alt="OHush" />
          </span>
          <p>A tiny audio splitter between the TV and the soundbar.</p>
        </div>
        <nav aria-label="Footer">
          <p>The product</p>
          <a href="#hear">How it works</a>
          <a href="#family">The family</a>
          <a href="#source">Open source</a>
        </nav>
        <div className="site-foot-note">
          <p>Take down big audio</p>
          <p>The show stays.</p>
          <p>© 2026 OHush</p>
        </div>
      </footer>
    </main>
  );
}
