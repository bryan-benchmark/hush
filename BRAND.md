# OHush brand

A consumer brand for people who want to decide what plays in their home. The first application is television commercials: quiet the ad, keep the picture, bring the show back.

This file is the source for the public site, and the rule for later packaging, email, and the app. The research contract still governs what the lab may claim. This file does not raise a detection score into a product promise.

## Archetype

The friendly rebel. Clever, confident, playful, and technically serious without sounding like a lab report.

The enemy is unwanted noise in the house. The enemy is not television, sport, or entertainment.

Emotional benefit: freedom and control.

Promise: Your home. Your sound.

The feeling to build is annoyance, then recognition, then relief, then delight. Do not try to make someone angrier about advertising.

## Messaging hierarchy

Use one level at a time. Do not give every line the same size.

1. Campaign. Tell commercials to hush.
2. What it is. OHush is designed to automatically quiet TV commercials and bring the sound back when your show returns.
3. The experience. Hear the difference. Commercial break? Make it your break.
4. The household. Game day. Less commercial audio in the house. The break you wanted. The remote stays down.
5. Credibility. Two numbers, both published, or no score at all.
6. Philosophy. It's your living room. Act like it. Your home. Your sound.
7. Action. Get early access. Coming soon. No payment required.

Alternate campaign line, for a later test, not a second hero: Keep the show. Lose the noise.

## Voice

Sound like a clever friend who got tired of the commercials and built something.

Short sentences. Contractions. Concrete nouns. Humor once in a while, then leave it alone.

Say this:

| Avoid | Say |
| --- | --- |
| AI-powered commercial detection | Designed to know when a commercial comes on. |
| Intelligent audio switching | Your sound switches. |
| Seamless integration | Plug it in. Sit down. |
| Revolutionize your entertainment | Enjoy the show. |
| Tiny audio splitter | A little device for the sound in the house. |
| Take down big audio | It's your living room. |
| Commercial-free for life | Designed to quiet the commercial and bring the show back. |
| Join the waitlist | Get early access. |

Do not lean on hush, noise, and quiet in every sentence. Do not say revolutionary, cutting-edge, seamless, next-generation, or guaranteed. Do not say OHush is the first or only product that mutes commercials.

Written name: OHush. The drawn wordmark stays the ink "hush" lockup next to the character. Do not reset the wordmark in Fraunces. Do not spell the company OHUSH in public copy.

## Visual system

The mark is already distinctive. Keep it.

Signature color is the brand purple `#3B1655`. It is in the vector kit, the character, and the app. A proposed hush orange was not adopted. Orange would fight the mark. A real color change starts with a new mark, not a stylesheet.

The page around the mark is a home, not a startup console.

| Token | Value | Use |
| --- | --- | --- |
| Canvas | `#F6F3EA` | Page background |
| Cream | `#FFFCF6` | Demo stage, inputs |
| Ink | `#1C1424` | Text and diagram lines |
| Accent | `#3B1655` | Buttons, the philosophy band, waveform |
| Sage | `#DCE6D7` | Relief. The hush moment and the break section |
| Stone | `#D8D5CC` | Rules and borders |
| Muted | `#4A453C` | Supporting copy |
| Danger | `#8C2F2F` | Form errors |

Use the purple in a few places. Do not paint every edge purple.

Display type is Fraunces, the face already loaded for the product. Body type is DM Sans. Do not add a third family. Do not switch the headlines to a geometric sans.

Headlines are large, tight, and sentence case. Body sits in a measure around 40rem. Sections are separated by type and surface, not by stacks of rounded cards. Buttons are square-cornered (4px), sentence case, and purple.

Layout width is 1200px. Desktop sections breathe. Mobile stacks to one column. The philosophy band is the high-contrast moment.

Motion is the waveform moving from a jagged commercial to a calm break. Nothing autoplays. `prefers-reduced-motion` skips the bar animation. The site does not flash.

## What the product may say

Verified against `HANDOFF.md`, `ohush_live/README.md`, and the landing page as of this pass.

| Claim | Status |
| --- | --- |
| The picture stays on the television. Audio is a separate path. | True of the prototype. Optical out of the TV, sound through another speaker. |
| Designed to quiet a commercial and restore the show. | Intent. Not a reliability claim. |
| Silence, rain, and a quieter original bed. | The prototype can play replacement beds, including silence and rain. |
| A finished retail device. | Does not exist. Label diagrams as the path being built. |
| A phone app you need nearby. | A plan. The prototype runs on a computer. |
| Spotify, or any streaming partnership. | Not true. Spotify on the old page was a mistake. The lab uses Spotify only as a "what are you watching" label. |
| Open source. | Not true. The repository is private and has no project license. |
| A published detection score. | Do not print one. Research numbers are not a product score. Publish commercial coverage and accidental show audio together, or publish neither. |
| Price, ship date, compatibility list, consumer privacy policy. | Not decided. Say so. |
| Internet required. | Not decided for a product. The prototype listens locally. The lab also uploads research recordings. |

The homepage illustration is synthesized sound. It is not a recording of OHush on a television. Say that next to the play button.

## Landing page

The public page is `apps/monitor/src/app/page.tsx`, styled by `apps/monitor/src/app/site.css`. The lab UI keeps its own styles in `globals.css`.

Order: hero, the annoyance, the demonstration, three steps and the optical path, household scenes, the break you choose, the two-number score, the living-room idea, questions, early access.

Primary action is Get early access. Email only. Extra questions come after a successful signup and can be skipped. A click is not a signup. Duplicate emails are acknowledged.

There is no analytics vendor on the site. Do not add one in a redesign. When one exists, count completed signups separately from button clicks, and keep mobile and desktop apart.

## Photography

The page does not use stock lifestyle photos. When real pictures exist, use homes, game day, families, kitchens, and the actual hardware. Label a render as a render. Do not show a factory that is not there. Do not use neural-network graphics.

## Experiments, in order

Run these when the page has enough traffic to tell the difference. A prettier page is not proof.

1. "Tell commercials to hush." against "OHush quiets the commercials and brings the show back."
2. The audio illustration against a silent explanation.
3. The whole house against game day as the first scene.
4. Quiet the commercial, against choosing the sound of the break.
5. Get early access, against Join the waitlist.

## This pass

December 2026.

Kept the character, the ink wordmark, Fraunces, and purple `#3B1655`, because they were already a brand.

Moved the page onto warm paper, sage, and stone so the house reads before the technology does. Added DM Sans for body copy.

Removed the claims the repo does not support: open source, Spotify playback, a finished splitter, "commercial-free noise for life," and "take down big audio."

Rebuilt the page as a sequence: what it is, the annoyance, a labeled illustration, the optical path, the household, the break, an empty score, the philosophy, the practical questions, then the email.
