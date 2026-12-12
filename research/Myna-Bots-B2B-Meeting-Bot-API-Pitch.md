# Myna Bots: B2B meeting-bot API pitch

Dec 11, 2026 · @Keerthan

## 1. Executive summary

**Meeting bots are expensive because of people and platform friction, not computing.** A bot costs roughly $0.05–$0.32 to run per recorded hour (our estimate), yet APIs list $0.45–$1.20 with transcription. The gap pays for lobby time, spare capacity and the engineers who keep bots working while Zoom, Google and Microsoft restrict them. A B2B capture API is viable for Myna only if it does not depend on bots.

- **The players:** Recall.ai leads, with an estimated $31M revenue run rate, a $38M Series B and "3000+ customers" claimed. Challengers (Meeting BaaS, Vexa, Attendee, MeetStream, Skribby, Nylas) list $0.30–$0.80 an hour (section 8).
- **Who uses what:** Grain and Krisp confirm using Recall. Gong and Read AI build their own bots. Otter and Fathom name no bot vendor, which suggests in-house bots. Fireflies is unresolved: Recall shows its logo, but Fireflies lists no bot vendor (section 8.2).
- **The platforms are closing the door:** Gong says Zoom is retiring third-party recording bots in mid-January 2027; Teams now detects and can block external bots; Meet denies risky joiners by default; Google switches off the Meet Media API on 15 Jan 2027 (section 3).
- **Buyers** are software companies: sales tools, recruiting, healthcare scribes, legal and productivity apps. Their complaints are price, minimums and bots that fail to get in (sections 4 and 5).
- **The gaps:** transcription bundled cheaply with capture, a no-retention promise, one API across bot and bot-free capture, supported self-hosting, and billing only for recorded time (section 9).
- **Doblin:** bots are copyable product performance. The defensible mix is profit model, structure and service: recorded-minutes billing with transcription included, on an owned low-cost stack, with nothing kept (section 10).
- **Recommendation:** build a capture API in two phases: bot-free capture first, reusing Myna's extension and Whisper stack; then Meet and Teams bots on Apache-licensed Vexa, and Zoom via RTMS. Break-even needs roughly 77,000–135,000 recorded hours a month with a two-engineer team, on our assumptions (section 11).
- **Biggest risks:** platform shutdowns, Google's terms, a price war with Recall, and recording lawsuits (section 12).

## 2. Why meeting bots are expensive

A meeting bot is a full video-call client running in the cloud for each meeting: usually a headless Chrome browser that joins as a participant, decodes everyone's audio and video, and records it. Computing is a small part of the price. Most of what vendors charge covers idle lobby time, spare capacity, and the engineers who keep bots working while Zoom, Google and Microsoft restrict them.

### 2.1 What one bot uses

| Bot type | CPU | Memory | Source |
| --- | --- | --- | --- |
| Recall Chrome bot, before optimisation | 4 cores "to run smoothly"; an optimisation later cut CPU by up to 50% and saved over $1M a year on AWS | n/a | [Recall](https://www.recall.ai/post/how-websockets-cost-us-1m-on-our-aws-bill) |
| Zoom Meeting SDK for web (closest to a browser bot), measured | 2.01 vCPU average | 1,047 MB peak | [Zoom benchmark](https://developers.zoom.us/blog/rtms-infrastructure-cost-savings/) (vendor) |
| Zoom Linux Meeting SDK, measured | 0.98 vCPU average | 365 MB peak | same |
| Attendee default per bot | 4 CPU requested | 4 GiB | [Attendee code](https://raw.githubusercontent.com/attendee-labs/attendee/main/bots/bot_pod_creator/bot_pod_creator.py) |
| Teams media bot with video | 1–2 sessions per core, Windows on Azure only | n/a | [Microsoft](https://learn.microsoft.com/en-us/microsoftteams/platform/bots/calls-and-meetings/requirements-considerations-application-hosted-media-bots) |

### 2.2 Cost per recorded hour (our estimates)

These are our calculations from list prices, not measurements. They assume a 45-minute meeting, 8 minutes of warm-up and lobby time, and a fleet that is 65% busy, which multiplies raw compute by 1.81.

| Setup | Raw compute per bot-hour | Per recorded hour, with overhead |
| --- | --- | --- |
| 4-vCPU Chrome bot, AWS c7i.xlarge on demand ($0.1785/h, [Vantage](https://instances.vantage.sh/aws/ec2/c7i.xlarge)) | $0.18 | about $0.32 |
| 2-vCPU bot, same machine | $0.09 | about $0.16 |
| 2-vCPU bot, AWS spot ($0.071/h) | $0.036 | about $0.06 |
| 2-vCPU bot, Hetzner dedicated AX102 (€259/month, 16 cores, [Hetzner](https://www.hetzner.com/dedicated-rootserver/matrix-ax/)) | €0.022 | about €0.04 |

The fixed cost is what makes small volumes expensive. Two engineers at an assumed $150k each fully loaded, plus first-year SOC 2 costs of at least $25k all-in ([Drata](https://drata.com/blog/soc-2-audit-cost)), comes to about $325k a year. Spread over 10,000 bot-hours a month that is $2.71 an hour; over 100,000 it is $0.27. On these assumptions, running your own bots beats Recall's $0.50 list price above roughly 60,000 bot-hours a month on Hetzner or spot capacity, about 80,000 on AWS on demand, and about 150,000 if each bot needs 4 vCPUs. Recall also bills lobby time, so its price per recorded hour is above $0.50.

### 2.3 Hidden costs

- **Lobby time is billed.** Recall counts waiting-room time as billable usage (its usage docs); its default waiting-room timeout is 20 minutes, and Teams has a fixed 30-minute lobby limit ([Recall docs](https://docs.recall.ai/docs/automatic-leaving-behavior)).
- **Platforms now screen bots.** Teams sends detected external bots to the lobby by default and lets admins block them ([Microsoft](https://learn.microsoft.com/en-us/microsoftteams/manage-external-bots)). Google Meet added a second join queue whose default is deny ([Google](https://workspaceupdates.googleblog.com/2026/02/safeguarded-guest-admit-flow-in-google-meet.html)). Zoom requires bots joining other accounts' meetings to be tied to a user who is present, from 2026 ([Zoom](https://developers.zoom.us/changelog/meeting-sdk/requiring-authorization-for-meetings-joined-outside-of-an-apps-account/)).
- **Bots break.** A Recall blog post notes that frequent joins can trigger CAPTCHAs and that Meet's page layout can change at any time ([Recall](https://www.recall.ai/blog/how-i-built-an-in-house-google-meet-bot)). An open issue reports Google Meet refusing every join since 12 Nov 2026 ("refused the join on 5 of 5 knocks") ([Vexa #2059](https://github.com/Vexa-ai/vexa/issues/2059)).
- **Zoom may be ending third-party recording bots.** Gong tells customers "Zoom is retiring third-party recording bots" and that its bot stops recording Zoom calls in mid-January 2027 ([Gong](https://help.gong.io/docs/move-to-native-zoom-recording-before-the-gong-recorder-retires)). We found no Zoom announcement with a date, but Zoom publishes a guide to replacing bots with its paid RTMS stream ([Zoom](https://godevelopers.zoom.us/blueprints/migrate-bot-to-rtms/)).

## 3. How to build a Meet, Zoom or Teams bot

The technology is well understood and open-source code exists. The hard part is that each platform offers a narrow official route and is closing the unofficial ones.

| Platform | Official route | Unofficial route | 2026 restrictions |
| --- | --- | --- | --- |
| **Zoom** | Meeting SDK bot with raw audio and video, after Zoom App Review; apps must request the host's permission to record ([Zoom](https://developers.zoom.us/docs/distribute/sdk-feature-review-requirements/)). Or RTMS: live media to your server with no bot, paid in Developer Pack credits ([Zoom](https://developers.zoom.us/docs/rtms/)); a Zoom forum account quotes $0.01 per meeting-minute without transcription ([forum](https://devforum.zoom.us/t/rtms-developer-pack-pricing-for-business-account/144203)) | Headless browser in the Zoom web client, as the open-source meetingbot project does ([code](https://raw.githubusercontent.com/meetingbot/meetingbot/main/src/bots/zoom/src/bot.ts)) | Bots joining other accounts' meetings must be tied to a user who is present, and are dropped when that user leaves ([Zoom](https://developers.zoom.us/changelog/meeting-sdk/requiring-authorization-for-meetings-joined-outside-of-an-apps-account/); [Recall](https://www.recall.ai/blog/zoom-obf)). Gong says Zoom is retiring third-party recording bots in mid-January 2027 ([Gong](https://help.gong.io/docs/move-to-native-zoom-recording-before-the-gong-recorder-retires)) |
| **Google Meet** | Only after the meeting: the Meet REST API returns recordings and transcripts ([Google](https://developers.google.com/workspace/meet/api/guides/overview)). The real-time Media API shuts down on 15 Jan 2027 ([Google](https://developers.google.com/workspace/meet/release-notes?hl=en)). Add-ons get no documented media access ([Google](https://developers.google.com/workspace/meet/add-ons/guides/overview)) | Headless Chrome joining as a guest or with a real Google account; Recall rotates accounts at about 30 concurrent sessions each ([Recall docs](https://docs.recall.ai/docs/google-meet-faq)) | A second join queue, deny by default, screens risky joiners ([Google](https://workspaceupdates.googleblog.com/2026/02/safeguarded-guest-admit-flow-in-google-meet.html)). Google's terms forbid bypassing its protective measures ([Google](https://policies.google.com/terms?hl=en-US)) |
| **Microsoft Teams** | Graph media bot: C# only, Windows Server in Azure, labelled developer preview ([Microsoft](https://learn.microsoft.com/en-us/microsoftteams/platform/bots/calls-and-meetings/requirements-considerations-application-hosted-media-bots)); media may not be recorded without policy-based recording ([Microsoft](https://learn.microsoft.com/en-us/graph/api/call-updaterecordingstatus?view=graph-rest-1.0)). Compliance recording works only inside your own organisation, through certified partners ([Microsoft](https://learn.microsoft.com/en-us/microsoftteams/teams-recording-compliance)) | Headless browser as a guest | Detected external bots go to the lobby by default; admins can block them outright ([Microsoft](https://learn.microsoft.com/en-us/microsoftteams/manage-external-bots)). The Bot Identification Program's public preview has reached capacity; Recall.ai, Otter, Read AI and Maestro Labs are registered ([Microsoft](https://learn.microsoft.com/microsoftteams/teams-bot-identification); [Office 365 IT Pros](https://office365itpros.com/2026/08/24/teams-meeting-notetaking-bots/)) |

### 3.1 Open-source starting points

| Project | Licence | GitHub stars | Platforms | Note |
| --- | --- | --- | --- | --- |
| [Vexa](https://github.com/Vexa-ai/vexa) | Apache-2.0 | 3,072 | Meet, Teams, Zoom | One container per bot; Whisper on a separate GPU box. The licence allows a hosted service |
| [Attendee](https://github.com/attendee-labs/attendee) | Elastic License 2.0 | 842 | Zoom, Meet, Teams | The licence bars offering it as a hosted service ([licence](https://raw.githubusercontent.com/attendee-labs/attendee/main/LICENSE)) |
| [meetingbot](https://github.com/meetingbot/meetingbot) | LGPL-3.0 | 302 | Meet, Teams, Zoom web | Terraform on AWS Fargate, 4 vCPU per bot |
| [screenapp meeting-bot](https://github.com/screenappai/meeting-bot) | MIT | 192 | Meet, Teams, Zoom | One meeting at a time per instance |

Star counts are from GitHub on 11 Dec 2026. For a hosted product, Vexa's Apache licence is the safest base; Attendee's would need a commercial agreement.

### 3.2 Routes that avoid a bot

- **Desktop recording SDK:** records on the user's computer with no participant tile. Recall's SDK runs in Electron on Windows and Apple Silicon Macs and costs the same as a bot hour ([Recall docs](https://docs.recall.ai/docs/desktop-sdk)).
- **Chrome extension:** `tabCapture` records the meeting tab after a user click ([Chrome](https://developer.chrome.com/docs/extensions/reference/api/tabCapture)). It is the route Myna's student product already plans to use; all speakers arrive as one mixed stream.
- **Zoom RTMS:** official and bot-free, but Zoom charges per meeting-minute for it.

## 4. Who uses bot APIs

Buyers are software companies that add meeting data to their own product, not end users. Recall's case studies span sales tools, recruiting, healthcare, legal and productivity apps ([Recall customers](https://www.recall.ai/customers)).

| Segment | Examples on Recall's site | What they need |
| --- | --- | --- |
| Sales and revenue tools | Apollo.io, Jiminny, Mixmax, Mindtickle, Sybill, Attention | Every sales call recorded and linked to the CRM. Jiminny replaced infrastructure it had "built and maintained for eight years" |
| Recruiting | BrightHire, Metaview (logo), Ashby (logo) | Interview transcripts and scorecards |
| Healthcare scribes | Circle Medical | Clinical notes; HIPAA and a BAA |
| Legal | Filevine | Deposition transcripts |
| Productivity and note-taking | ClickUp, Fellow, Grain, Claap, Mem.ai | Notes, summaries, search |
| Incident response | incident.io, Rootly | Records of incident calls |

### 4.1 Personas

*Composites built from the evidence above, not interviews.*

- **Seed-stage founder building a niche note-taker** (for example for advisers or tutors). Needs Zoom, Meet and Teams in a week, pays per hour, is price-sensitive below 10,000 hours a month. This is who Recall's $0.25/h startup rate targets.
- **Platform engineer at a growth-stage sales tool.** Already spends tens of thousands of dollars a month on bot hours, cares about reliability, speaker labels and data residency, and periodically asks whether to build in-house.
- **Compliance lead in healthcare, legal or finance.** Needs recordings kept in their own region or cloud, a BAA, and audit trails. Attendee cites a hospital that cannot send data "to external systems" ([Attendee](https://attendee.dev/)).

## 5. Customer pain points

Developers complain most about price and minimums, then about bots failing to get in. Reddit and G2 could not be read; the evidence below is from Hacker News, GitHub and developer blogs.

| Pain point | Evidence |
| --- | --- |
| **Price and minimums** | "$1/h is unsustainable for what we are building" ([HN](https://news.ycombinator.com/item?id=43023464), Feb 2025) · Recall "charges $1000 / month minimum, so I decided to build my own" ([HN](https://news.ycombinator.com/item?id=44225794), Jun 2025) · "70 cents per hour is a mountain of fees" ([HN](https://news.ycombinator.com/item?id=45199648), Sep 2025). Recall has since cut its price to $0.50 and dropped the monthly fee |
| **Building it is painful** | "a huge PITA to set up infrastructure to get bots to join meetings" ([HN](https://news.ycombinator.com/item?id=45199648), Sep 2025) |
| **Bots refused or stuck** | Google Meet "refused the join on 5 of 5 knocks" ([Vexa #2059](https://github.com/Vexa-ai/vexa/issues/2059), Nov 2026) · Teams waiting-room failures above 20 participants ([Attendee #817](https://github.com/attendee-labs/attendee/issues/817), May 2026) · hosted Zoom bots join but never start recording ([Attendee #1224](https://github.com/attendee-labs/attendee/issues/1224), Dec 2026) |
| **People reject bots** | "I have a tendency to reject all the bots joining my meeting" ([HN](https://news.ycombinator.com/item?id=43023464), Feb 2025) |
| **Speaker separation** | "Attendee was only sending mixed audio packets" ([dev.to](https://dev.to/angad_2002/my-journey-with-pipecat-attendee-and-hacking-the-infrastructure-3cea), Oct 2025) |
| **Privacy and data control** | On Recall's subprocessors: "Data shared with 25 … Yikes!" ([HN](https://news.ycombinator.com/item?id=45199648), Sep 2025) |
| **Paying for time that records nothing** | Meeting BaaS charges tokens "even when a bot has not been accepted" ([Meeting BaaS](https://www.meetingbaas.com/en/pricing)) |

## 6. Market research

No research firm sizes the bot-API layer itself. The best signal is Recall: an estimated $31M a year in revenue in January 2026, up 211% year on year; Recall itself cited a "$10 million-plus" run rate in September 2025 ([Sacra](https://sacra.com/research/recall-ai-at-31m-year/), an analyst estimate; [SiliconANGLE](https://siliconangle.com/2025/09/05/recall-ai-lands-38m-unlock-spoken-data-scale/)). At its $0.50 list price, $31M would be about 62 million bot-hours a year (our arithmetic; discounts mean more hours, while transcription and storage add-ons mean fewer).

| Market | Estimate | Publisher |
| --- | --- | --- |
| AI meeting assistants | $3.5B (2025) to $21.5B (2033), 25.8% a year | [Grand View Research](https://www.grandviewresearch.com/industry-analysis/ai-meeting-assistant-market-report) |
| AI meeting assistants | $2.79B (2024) to $34.28B (2035), 25.62% a year | [Market Research Future](https://www.marketresearchfuture.com/reports/ai-meeting-assistants-industry-12218) |
| Conversation intelligence (includes contact centres) | $23.14B (2024) to $57.87B (2034), 9.6% a year | [Market.us](https://market.us/report/conversation-intelligence-software-market/) |
| Speech-to-text APIs | $2.44B (2025) to $7.21B (2031), 20.23% a year | [Mordor Intelligence](https://www.mordorintelligence.com/industry-reports/speech-to-text-api-market) |

The customer base is growing fast. Recall reported more than 1,500 customers in September 2025 ([SiliconANGLE](https://siliconangle.com/2025/09/05/recall-ai-lands-38m-unlock-spoken-data-scale/)) and claims "3000+" today ([Recall](https://www.recall.ai/)). Skribby said its monthly revenue rose 327% in 2026 before Alianza bought it ([Alianza](https://www.alianza.com/whats-new/alianza-aquires-skribby/)).

## 7. Industry landscape

The meeting platforms are turning against bots and selling their own data pipes instead, while lawsuits raise the stakes for anyone who keeps recordings.

### 7.1 Value chain

| Layer | Who | Note |
| --- | --- | --- |
| Meeting platforms | Zoom, Google, Microsoft | Control access; now sell native routes (Zoom RTMS) or bundle their own AI notes |
| Capture infrastructure | Recall.ai, Meeting BaaS, Attendee, Vexa, Nylas, MeetStream | Bots, desktop SDKs, platform streams |
| Transcription | Deepgram, AssemblyAI, OpenAI, Groq, ElevenLabs | $0.04–$0.36 per audio hour in batch ([Groq](https://console.groq.com/docs/speech-to-text); [OpenAI](https://developers.openai.com/api/docs/pricing)) |
| Applications | Gong, Grain, BrightHire, ClickUp, note-takers | Sell to end users |

### 7.2 Platform moves

- **Zoom:** RTMS generally available since June 2025 and sold through Developer Pack credits; self-service purchase since 30 Jun 2026 ([Zoom forum](https://devforum.zoom.us/t/rtms-self-service-purchasing-is-now-available/144524)). Recall is an official RTMS reseller ([Zoom](https://developers.zoom.us/blog/zoom-recall-ai-partnership/)). Gong says Zoom is retiring third-party recording bots ([Gong](https://help.gong.io/docs/move-to-native-zoom-recording-before-the-gong-recorder-retires)).
- **Google:** Meet Media API off on 15 Jan 2027; a deny-by-default queue for risky joiners since spring 2026 (section 3).
- **Microsoft:** external-bot detection and blocking; Copilot's Facilitator writes notes natively with a Copilot licence ([Microsoft](https://support.microsoft.com/en-us/office/facilitator-in-microsoft-teams-meetings-37657f91-39b5-40eb-9421-45141e3ce9f6)).
- **Organisations:** Virginia Tech blocks Otter, Read.ai and Fireflies ([VT](https://news.vt.edu/notices/it/2026/03/it-ai-meeting-assistants.html)); UW-Madison has blocked their domains in university Zoom since Oct 2024 ([UW](https://kb.wisc.edu/QueryLibrary/news.php?id=13451)).

### 7.3 Money and lawsuits

| Date | Event |
| --- | --- |
| Sep 2025 | Recall raises a $38M Series B at a $250M valuation ([SiliconANGLE](https://siliconangle.com/2025/09/05/recall-ai-lands-38m-unlock-spoken-data-scale/)) |
| Dec 2025 | Fireflies.AI sued under Illinois BIPA over "biometric voice data" (Cruz v. Fireflies.AI Corp.; source in section 13) |
| Mar 2026 | Granola raises $125M at $1.5B ([TechCrunch](https://techcrunch.com/2026/03/25/granola-raises-125m-hits-1-5b-valuation-as-it-expands-from-meeting-notetaker-to-enterprise-ai-app/)) |
| Jul 2026 | Chamberlain v. Granola targets bot-free capture ([Barnes & Thornburg](https://btlaw.com/en/insights/alerts/2026/what-the-granola-class-action-means-for-companies-building-and-deploying-conversation-capture-tools)) |
| Aug 2026 | Court lets core wiretap and biometric claims against Otter proceed ([order](https://storage.courtlistener.com/recap/gov.uscourts.cand.454675/gov.uscourts.cand.454675.68.0.pdf)) |
| Sep 2026 | Alianza buys Skribby; Superhuman buys Fathom ([Superhuman](https://blog.superhuman.com/superhuman-acquires-fathom/)) |
| Oct 2026 | Otter takes $320M in non-equity financing ([TechCrunch](https://techcrunch.com/2026/10/20/otter.ai-raises-320-million-from-general-catalysts-growth-fund-for-its-meeting-tool/)) |

The Otter ruling matters for infrastructure vendors. The court noted that a vendor acting only as "an extension" of its customer is not an eavesdropper, but Otter could be one because it allegedly uses recordings "for its own commercial purposes", including training. A bot API that never keeps or trains on customer audio is in a safer position.

## 8. Competitor analysis

Recall.ai dominates the category, and a handful of smaller vendors undercut it on price. Among the big note-takers, only two publicly confirm they rent bots from Recall; the largest players build their own or name no vendor. The gap between price and cost is wide: bot APIs list $0.45–$1.20 an hour with transcription, while the founder of source-available rival Attendee says "our costs are about 8 cents per hour" ([Hacker News](https://news.ycombinator.com/item?id=45204335), Sep 2025).

&#91;embedded content: Vendor pricing pages read 11 Dec 2026 · cheapest self-serve list price · Meeting BaaS: $0.50 token, Gladia transcription +0.25 token · cost line: Attendee founder on Hacker News, 10 Sep 2025\]

### 8.1 Bot API vendors

| Vendor | List price | Platforms | Open source | Funding and scale | Named customers |
| --- | --- | --- | --- | --- | --- |
| [Recall.ai](https://www.recall.ai/pricing) | $0.50/h, billed by the second; first 5 h free; startups can apply for $0.25/h for their first 10,000 h; transcription +$0.15/h; storage free 7 days, then $0.05/h per 30 days | Zoom, Meet, Teams, Webex, Slack Huddles, GoTo; Desktop Recording SDK | No | Series B $38M at a $250M valuation, Sep 2025; revenue run rate "$10 million-plus" then ([SiliconANGLE](https://siliconangle.com/2025/09/05/recall-ai-lands-38m-unlock-spoken-data-scale/)); Sacra *estimates* $31M ARR in Jan 2026 ([Sacra](https://sacra.com/research/recall-ai-at-31m-year/)); claims "3000+ customers" ([Recall](https://www.recall.ai/)) | HubSpot, ClickUp, Calendly, Apollo, Grain, BrightHire, Jiminny ([customers](https://www.recall.ai/customers)) |
| [Meeting BaaS](https://www.meetingbaas.com/pricing) | Token packs $0.50 down to $0.35 per recording hour; Gladia transcription +0.25 token; plans $0–$299/month | Zoom, Meet, Teams | Homepage claims "100% Self-hostable" | Not found; homepage claims both "50+" companies and "thousands of customers" | None named |
| [Attendee](https://attendee.dev/pricing) | Hosted: 5 h free, then $0.50/h, down to $0.35/h at volume; transcription included | Zoom, Meet, Teams | Source-available, Elastic License 2.0 ([GitHub](https://github.com/attendee-labs/attendee)) | Not found | 15Five, Endurosat, AIntegrator (homepage) |
| [Vexa](https://vexa.ai/pricing) | $0.30/bot-hour, transcription +$0.20/h | Meet, Teams, Zoom | Apache-2.0 ([GitHub](https://github.com/Vexa-ai/vexa)) | Not found | None named |
| [Nylas Notetaker](https://www.nylas.com/pricing/) | $15/month for 10 h, then $0.80/h; Pro $49 for 70 h, then $0.70/h; Pro annual $43 for 70 h, then $0.65/h; transcription included | Zoom, Meet, Teams | No | Part of Nylas | None named |
| [MeetStream](https://meetstream.ai/pricing) | $0.35/bot-hour, down to $0.25 at volume; transcription +$0.10/h | Zoom, Meet, Teams | No | Pre-seed $125K, May 2025 ([Caplight](https://www.caplight.com/company/meetstream)) | MeetMinutes, Thunai, HiNoter |
| [Skribby](https://skribby.io/) | $0.35/h; bring your own transcription key | Zoom, Meet, Teams | No | Acquired by Alianza, Sep 2026 ([Alianza](https://www.alianza.com/whats-new/alianza-aquires-skribby/)) | Not named |
| [Telnyx Meeting API](https://telnyx.com/pricing/meeting-api) | $0.02/min (≈$1.20/h), live transcription included; beta | Zoom, Meet, Teams | No | Part of Telnyx | n/a |

Recall cut its pay-as-you-go price from $0.70 to $0.50 an hour in 2026 ([Recall](https://www.recall.ai/blog/new-recall-ai-pricing-for-2026)). On Hacker News the Attendee founder wrote that Recall "charges $1000 / month minimum, so I decided to build my own" ([Jun 2025](https://news.ycombinator.com/item?id=44225794)); Recall's current pay-as-you-go plan has no monthly fee.

### 8.2 Which bot do the big note-takers use?

| Note-taker | Verdict | Evidence |
| --- | --- | --- |
| Grain | Uses Recall | [Recall case study](https://www.recall.ai/customers/grain): Grain built its own Zoom bot, then moved to Recall |
| Krisp | Uses Recall for its optional bot | Krisp's [subprocessor list](https://trust.krisp.ai/subprocessors): Recall.ai, "Meeting bot API service" |
| Fireflies | Unresolved | Its logo is on [recall.ai](https://www.recall.ai/), but its own [subprocessor list](https://trust.fireflies.ai/subprocessors) names no bot vendor |
| Notta, Circleback | Recall shows their logos | No case study, nothing from the companies |
| Gong | Builds its own | "the Gong recorder (the Gong bot)" uses "the Zoom Meeting SDK" ([Gong](https://help.gong.io/docs/faqs-for-zoom-integration-with-the-gong-bot)) |
| Read AI | Builds its own | Job post, Jul 2026: "building the infrastructure that powers our meeting bots" ([Read AI](https://jobs.ashbyhq.com/read-ai)) |
| Otter, Fathom | Not found | Neither [Otter's](https://otter.ai/subprocessors) nor [Fathom's](https://trust.fathom.video/subprocessors) subprocessor list names a bot vendor, which suggests, without proving, that they run their own |
| Granola, Jamie, Bluedot, Tactiq | No bot | Capture audio on the user's device or in the browser |

### 8.3 Platform-native alternatives

- **Zoom RTMS** (Realtime Media Streams) sends live audio, video and transcripts to an app's server with "no participant tile, no waiting room"; it is sold through Zoom Developer Pack credits ([Zoom](https://godevelopers.zoom.us/blueprints/migrate-bot-to-rtms/)). Recall resells it as an official partner ([Zoom](https://developers.zoom.us/blog/zoom-recall-ai-partnership/)).
- **Desktop recording SDKs** capture meetings on the user's own computer without a bot; Recall prices its SDK the same as a bot hour ([Recall](https://www.recall.ai/pricing)).
- **Google Meet REST API** returns recordings, transcripts and smart notes after a meeting; the real-time Meet Media API shuts down on 15 Jan 2027 ([Google](https://developers.google.com/workspace/meet/release-notes?hl=en)).

## 9. Gaps in the market

Competing with Recall on bots alone means a price war against a funded leader, on a route the platforms are closing. The openings are around the bot, not in it.

| Gap | Evidence | Who comes closest |
| --- | --- | --- |
| **1. Cheap transcription bundled with capture** | Bot vendors charge about $0.09–$0.20 an hour extra for transcription (section 8), while Whisper on Groq costs $0.04 an hour ([Groq](https://console.groq.com/docs/speech-to-text)) | Vexa (own Whisper, but +$0.20/h hosted) |
| **2. No retention, no training, by design** | The Otter ruling turned partly on the vendor's own use of recordings (section 7.3); developers object to long subprocessor lists (section 5) | None states it as a product promise |
| **3. One API across bot and bot-free capture** | Bots face blocking on all three platforms (section 3); Zoom pushes RTMS; Recall sells its desktop SDK separately | Recall (bots, desktop SDK and RTMS reselling, as separate products) |
| **4. Self-hosted or in-region, with support** | A hospital that cannot send data "to external systems" ([Attendee](https://attendee.dev/)); Attendee's licence forbids others hosting it | Attendee (own enterprise plan), Vexa (Apache, community support) |
| **5. Pay only for recorded time** | Recall and Meeting BaaS bill lobby and waiting time (section 2.3) | None found |
| **6. Many languages** | Whisper covers 99 languages ([model card](https://huggingface.co/openai/whisper-large-v3-turbo)); most bot vendors defer to whichever provider the customer picks | Bring-your-own-key vendors |

## 10. Where to innovate: Doblin's Ten Types

Doblin warns that product performance is "often the easiest for competitors to copy" and suggests combining "three or four types to open up new possibilities" ([Doblin, Ten Types](https://www.deloittedigital.com/us/en/accelerators/ten-types.html)). Bots themselves are exactly that kind of copyable product: four open-source projects already exist. So the moves below sit mostly outside the bot.

| Type | What incumbents do | Myna's move |
| --- | --- | --- |
| **Configuration** |  |  |
| Profit model | Per-hour billing including lobby time; transcription as a paid add-on | Charge only for recorded minutes, with transcription included |
| Network | Recall: Zoom RTMS reseller, Teams Bot Identification Program, HubSpot and Salesforce Ventures as investors | Build on Apache-licensed Vexa and contribute back; partner with Zoom RTMS rather than fight it |
| Structure | Rented cloud fleets; Recall's AWS bill was big enough that one fix saved over $1M a year | Owned bare-metal servers for bots and an owned GPU for Whisper (section 2.2) |
| Process | One capture method per product | A router that picks the allowed route per meeting: RTMS, Meet REST, bot, extension or desktop |
| **Offering** |  |  |
| Product performance | Mixed audio from some vendors; English-first transcription | Speaker labels from platform events plus diarisation; 99 languages |
| Product system | Separate bot, desktop and calendar products | One API and one transcript format across the desktop app, Chrome extension and bots |
| **Experience** |  |  |
| Service | Retention by default; long subprocessor lists | Delete audio after transcription; no training; region pinning; paid support for self-hosting |
| Channel | Sales-led enterprise deals; Launch HN | Open source on GitHub; self-serve sign-up |
| Brand | "The API for meeting recording" | The capture API that keeps nothing |
| Customer engagement | Standard API docs | Developer experience in the style of Stripe: test mode, a CLI, generated SDKs ([Auchenberg](https://kenneth.io/post/insights-from-building-stripes-developer-platform-and-api-developer-experience-part-1)) |

The combination that is hardest to copy is profit model + structure + service: billing only recorded minutes with transcription included works only with an owned, low-cost stack, and a no-retention promise is awkward for incumbents whose products depend on stored recordings.

## 11. Product concept and unit economics

**Myna Capture API: one API that gets the audio out of any meeting by whatever route is allowed, transcribes it on Myna's own Whisper stack, and keeps nothing.** Build it in two phases, so the business does not depend on bots the platforms are closing.

### 11.1 Phases

1. **Bot-free first.** Expose what Myna already builds for students as an API: the Chrome extension (tab capture), desktop capture, and uploads, all into hosted Whisper with speaker labels. No platform can block it, and it reuses existing work.
2. **Bots where they still work.** Add Meet and Teams bots on Apache-licensed Vexa, and Zoom through RTMS rather than a Meeting SDK bot, given Gong's report that Zoom is retiring third-party recording bots. A router picks the route per meeting.

### 11.2 Unit economics (our estimates)

| Item | Per recorded hour | Basis |
| --- | --- | --- |
| Bot compute, 2-vCPU bot on Hetzner AX102, with overhead | about €0.04 | Section 2.2 |
| Bot compute, same bot on AWS on demand | about $0.16 | Section 2.2 |
| Transcription on hosted Whisper turbo | $0.04 | [Groq](https://console.groq.com/docs/speech-to-text) |
| Transcription on Myna's own GPU | not yet measured | SPEC.md target only |
| Zoom RTMS fee, if used | about $0.60 per meeting-hour, before transcription | $0.01/min quoted on [Zoom's forum](https://devforum.zoom.us/t/rtms-developer-pack-pricing-for-business-account/144203) |

So a bot hour with transcription costs roughly $0.09–$0.20 to serve outside Zoom (our estimate). Zoom via RTMS (about $0.60 an hour before transcription) costs more than most bot list prices, which is why Zoom's change squeezes every vendor.

The fixed costs decide viability. With the assumed $325k a year for two engineers and a SOC 2 audit (section 2.2), break-even at $0.45 an hour all-in (MeetStream's level) is about 77,000 recorded hours a month; at $0.30 it is about 135,000 (our arithmetic, with $0.10 variable cost). A one-person team lowers this, but business buyers will still ask for SOC 2.

### 11.3 First customers

- Edtech and tutoring products that want lecture and session transcripts, building on Myna's student work.
- Compliance-bound buyers in healthcare, legal and the EU who need no retention, region pinning or self-hosting.
- Seed-stage note-taker startups in non-English markets, where Whisper's language coverage matters.

## 12. Risks and mitigations

| Risk | Evidence | Mitigation |
| --- | --- | --- |
| **Platforms shut bots out** | Gong: Zoom "is retiring third-party recording bots", mid-January 2027; Teams blocks detected bots; Meet denies risky joiners by default (section 3) | Lead with bot-free capture; use Zoom RTMS and the Meet REST API where allowed; treat bots as an add-on |
| **Google's terms** | Google forbids bypassing its protective measures and may suspend accounts ([Google](https://policies.google.com/terms?hl=en-US)) | Join only as an invited or admitted participant; never defeat CAPTCHAs; get legal advice before launch |
| **Price war with a funded leader** | Recall cut to $0.50, offers $0.25 to startups, raised $38M (section 8) | Compete on bundled transcription, no retention and self-hosting, not on bot price alone |
| **Recording lawsuits** | Core claims against Otter proceed; Fireflies sued under Illinois BIPA in Dec 2025; Granola sued over bot-free capture (section 7.3) | Delete audio after transcription; no training; require customers to show recording notices; no voiceprints stored |
| **Compliance cost** | A first SOC 2 costs most startups $25k–$50k all-in ([Drata](https://drata.com/blog/soc-2-audit-cost)); healthcare buyers need a BAA | Budget it before selling to enterprises; start with buyers who accept self-hosting |
| **Licence traps** | Attendee's Elastic License forbids offering it as a hosted service ([licence](https://raw.githubusercontent.com/attendee-labs/attendee/main/LICENSE)) | Build on Apache-licensed Vexa or own code |
| **Teams bot recognition closed** | The Bot Identification Program's public preview has reached capacity ([Microsoft](https://learn.microsoft.com/microsoftteams/teams-bot-identification)) | Apply early; rely on the Teams desktop or browser capture meanwhile |
| **Zoom RTMS costs more than bots** | About $0.60 per meeting-hour before transcription, quoted by a Zoom forum account ([Zoom forum](https://devforum.zoom.us/t/rtms-developer-pack-pricing-for-business-account/144203)) | Pass the Zoom fee through at cost; push Zoom users to desktop capture |

## 13. Sources

All pages were read on 11 December 2026 by three research agents and checked where noted. Cost figures marked "our estimate" are calculations from the list prices below, not measurements. Reddit and G2 blocked automated reading.

Added after the fact-check: [Recall usage calculation](https://docs.recall.ai/docs/calculating-usage) (lobby time is billable) · [Data Privacy + Security Insider on Cruz v. Fireflies.AI](https://www.dataprivacyandsecurityinsider.com/2025/12/lawsuit-alleges-fireflies-ai-corp-illegally-collects-biometric-data-from-virtual-meetings/) · [Zoom RTMS general availability](https://developers.zoom.us/changelog/rtms/june-25-2025/) · [Meeting BaaS homepage](https://www.meetingbaas.com/)

### Platforms

- **Zoom:** [SDK review requirements](https://developers.zoom.us/docs/distribute/sdk-feature-review-requirements/) · [RTMS docs](https://developers.zoom.us/docs/rtms/) · [Bot-to-RTMS migration guide](https://godevelopers.zoom.us/blueprints/migrate-bot-to-rtms/) · [Authorization change for external meetings](https://developers.zoom.us/changelog/meeting-sdk/requiring-authorization-for-meetings-joined-outside-of-an-apps-account/) · [Zoom and Recall partnership](https://developers.zoom.us/blog/zoom-recall-ai-partnership/) · [RTMS cost benchmark](https://developers.zoom.us/blog/rtms-infrastructure-cost-savings/) · [RTMS self-service purchasing](https://devforum.zoom.us/t/rtms-self-service-purchasing-is-now-available/144524) · [RTMS pricing thread](https://devforum.zoom.us/t/rtms-developer-pack-pricing-for-business-account/144203)
- **Google:** [Meet REST API overview](https://developers.google.com/workspace/meet/api/guides/overview) · [Meet release notes](https://developers.google.com/workspace/meet/release-notes?hl=en) · [Meet add-ons overview](https://developers.google.com/workspace/meet/add-ons/guides/overview) · [Safeguarded guest admit flow](https://workspaceupdates.googleblog.com/2026/02/safeguarded-guest-admit-flow-in-google-meet.html) · [Google Terms of Service](https://policies.google.com/terms?hl=en-US)
- **Microsoft:** [Application-hosted media bots](https://learn.microsoft.com/en-us/microsoftteams/platform/bots/calls-and-meetings/requirements-considerations-application-hosted-media-bots) · [updateRecordingStatus](https://learn.microsoft.com/en-us/graph/api/call-updaterecordingstatus?view=graph-rest-1.0) · [Compliance recording](https://learn.microsoft.com/en-us/microsoftteams/teams-recording-compliance) · [Manage external bots](https://learn.microsoft.com/en-us/microsoftteams/manage-external-bots) · [Bot Identification Program](https://learn.microsoft.com/microsoftteams/teams-bot-identification) · [Facilitator](https://support.microsoft.com/en-us/office/facilitator-in-microsoft-teams-meetings-37657f91-39b5-40eb-9421-45141e3ce9f6) · [Office 365 IT Pros on notetaking bots](https://office365itpros.com/2026/08/24/teams-meeting-notetaking-bots/)
- **Gong:** [Move to native Zoom recording](https://help.gong.io/docs/move-to-native-zoom-recording-before-the-gong-recorder-retires) · [Zoom integration FAQ](https://help.gong.io/docs/faqs-for-zoom-integration-with-the-gong-bot)

### Bot API vendors

- **Recall.ai:** [Pricing](https://www.recall.ai/pricing) · [Home](https://www.recall.ai/) · [Customers](https://www.recall.ai/customers) · [Grain case study](https://www.recall.ai/customers/grain) · [2026 pricing change](https://www.recall.ai/blog/new-recall-ai-pricing-for-2026) · [Zoom OBF](https://www.recall.ai/blog/zoom-obf) · [In-house Meet bot](https://www.recall.ai/blog/how-i-built-an-in-house-google-meet-bot) · [WebSockets AWS bill](https://www.recall.ai/post/how-websockets-cost-us-1m-on-our-aws-bill) · [Leaving behaviour](https://docs.recall.ai/docs/automatic-leaving-behavior) · [Meet FAQ](https://docs.recall.ai/docs/google-meet-faq) · [Desktop SDK](https://docs.recall.ai/docs/desktop-sdk)
- **Others:** [Meeting BaaS pricing](https://www.meetingbaas.com/pricing) · [Meeting BaaS pricing (EN)](https://www.meetingbaas.com/en/pricing) · [Attendee](https://attendee.dev/) · [Attendee pricing](https://attendee.dev/pricing) · [Vexa pricing](https://vexa.ai/pricing) · [Nylas pricing](https://www.nylas.com/pricing/) · [MeetStream pricing](https://meetstream.ai/pricing) · [MeetStream on Caplight](https://www.caplight.com/company/meetstream) · [Skribby](https://skribby.io/) · [Alianza acquires Skribby](https://www.alianza.com/whats-new/alianza-aquires-skribby/) · [Telnyx Meeting API pricing](https://telnyx.com/pricing/meeting-api)
- **Open source:** [Vexa](https://github.com/Vexa-ai/vexa) · [Attendee](https://github.com/attendee-labs/attendee) · [Attendee licence](https://raw.githubusercontent.com/attendee-labs/attendee/main/LICENSE) · [Attendee bot pod defaults](https://raw.githubusercontent.com/attendee-labs/attendee/main/bots/bot_pod_creator/bot_pod_creator.py) · [meetingbot](https://github.com/meetingbot/meetingbot) · [meetingbot Zoom bot code](https://raw.githubusercontent.com/meetingbot/meetingbot/main/src/bots/zoom/src/bot.ts) · [screenapp meeting-bot](https://github.com/screenappai/meeting-bot)

### Who uses what

[Krisp subprocessors](https://trust.krisp.ai/subprocessors) · [Fireflies subprocessors](https://trust.fireflies.ai/subprocessors) · [Otter subprocessors](https://otter.ai/subprocessors) · [Fathom subprocessors](https://trust.fathom.video/subprocessors) · [Read AI jobs](https://jobs.ashbyhq.com/read-ai)

### Developer evidence

[HN: Attendee founder on cost](https://news.ycombinator.com/item?id=45204335) · [HN: Show HN Attendee](https://news.ycombinator.com/item?id=44225794) · [HN: Feb 2025 thread](https://news.ycombinator.com/item?id=43023464) · [HN: Launch HN Recall](https://news.ycombinator.com/item?id=45199648) · [Vexa issue #2059](https://github.com/Vexa-ai/vexa/issues/2059) · [Attendee issue #817](https://github.com/attendee-labs/attendee/issues/817) · [Attendee issue #1224](https://github.com/attendee-labs/attendee/issues/1224) · [dev.to: Pipecat and Attendee](https://dev.to/angad_2002/my-journey-with-pipecat-attendee-and-hacking-the-infrastructure-3cea)

### Market, money and law

[Sacra on Recall](https://sacra.com/research/recall-ai-at-31m-year/) · [SiliconANGLE on Recall's Series B](https://siliconangle.com/2025/09/05/recall-ai-lands-38m-unlock-spoken-data-scale/) · [Grand View: AI meeting assistants](https://www.grandviewresearch.com/industry-analysis/ai-meeting-assistant-market-report) · [MRFR: AI meeting assistants](https://www.marketresearchfuture.com/reports/ai-meeting-assistants-industry-12218) · [Market.us: conversation intelligence](https://market.us/report/conversation-intelligence-software-market/) · [Mordor: speech-to-text API](https://www.mordorintelligence.com/industry-reports/speech-to-text-api-market) · [TechCrunch: Granola](https://techcrunch.com/2026/03/25/granola-raises-125m-hits-1-5b-valuation-as-it-expands-from-meeting-notetaker-to-enterprise-ai-app/) · [TechCrunch: Otter](https://techcrunch.com/2026/10/20/otter.ai-raises-320-million-from-general-catalysts-growth-fund-for-its-meeting-tool/) · [Superhuman acquires Fathom](https://blog.superhuman.com/superhuman-acquires-fathom/) · [Otter dismissal order](https://storage.courtlistener.com/recap/gov.uscourts.cand.454675/gov.uscourts.cand.454675.68.0.pdf) · [Barnes & Thornburg on Granola](https://btlaw.com/en/insights/alerts/2026/what-the-granola-class-action-means-for-companies-building-and-deploying-conversation-capture-tools) · [Virginia Tech](https://news.vt.edu/notices/it/2026/03/it-ai-meeting-assistants.html) · [UW-Madison](https://kb.wisc.edu/QueryLibrary/news.php?id=13451)

### Costs and technology

[AWS c7i.xlarge (Vantage)](https://instances.vantage.sh/aws/ec2/c7i.xlarge) · [Hetzner AX servers](https://www.hetzner.com/dedicated-rootserver/matrix-ax/) · [Drata: SOC 2 cost](https://drata.com/blog/soc-2-audit-cost) · [Groq speech-to-text](https://console.groq.com/docs/speech-to-text) · [OpenAI pricing](https://developers.openai.com/api/docs/pricing) · [Chrome tabCapture](https://developer.chrome.com/docs/extensions/reference/api/tabCapture) · [Whisper large-v3-turbo model card](https://huggingface.co/openai/whisper-large-v3-turbo)

### Innovation framework

[Doblin: Ten Types of Innovation](https://www.deloittedigital.com/us/en/accelerators/ten-types.html) · [Auchenberg on Stripe's developer platform](https://kenneth.io/post/insights-from-building-stripes-developer-platform-and-api-developer-experience-part-1)
