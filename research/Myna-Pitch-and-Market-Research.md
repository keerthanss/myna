# Myna: Pitch & Market Research

Dec 2, 2026 · @Keerthan

## 1. Executive summary

**Hosted Myna can serve students without a GPU by keeping capture on their own device and running Whisper on a shared server.** That brings the cost of a lecture hour down to cents, against the dollars incumbents charge per hour. There is no technical moat, so the case rests on running at a lower cost than anyone else, and on privacy and a free local version, which the funded rivals do not offer.

- **The market is large in people, small in spend per person.** About 269 million higher-education students worldwide; 95% of UK undergraduates now use AI; but at one US college only 11.3% of AI users pay for any AI service (section 5).
- **Transcription is a commodity.** Hosted Whisper costs $0.04 an audio hour; the cheapest capped app plan we found costs $0.27 per transcribed hour, many cost over $1, and unlimited plans cost $8–$20 a month (sections 6 and 7).
- **Competition is crowded but fragmented.** Meeting note-takers, upload transcribers, student study apps and free bundled tools each leave a trade-off. **Notta** comes closest to the full job: 30 hours a month, 5-hour recordings, botless capture and uploads for $8.17 a month billed yearly (section 7).
- **Students' pain points are price, session caps, billing traps, bot bans and privacy** (section 4).
- **The beachhead is lecture-heavy students**, then online learners, disabled students in England who may lose DSA-funded software, multilingual students and researchers (section 3).
- **The concept:** phone, Chrome tab capture and uploads feed one hosted pipeline, built from the engine desktop Myna already ships. No bot joins any call (section 10).
- **Where to innovate (Doblin):** the profit model, structure and process together. Term-based pricing is only possible because the cost base is near wholesale (section 9).
- **Main risks:** recording-consent and voice-data lawsuits, a funded rival or platform matching the price, and lecture-hall audio quality. Each has a design answer (section 11).

**Next steps:** measure turbo and distil-large-v3 batch speed and server diarisation speed; build the Chrome extension and upload web app; pilot with one course cohort; then set prices from the measured cost.

## 2. The problem

Myna is designed to transcribe a lecture hour in 6–10 minutes on a 6 GB gaming GPU, fully offline (a design target, not yet measured). Most students do not own one. What they can use instead is built and priced for office meetings, so whole lectures, every week, cost more than a student budget allows.

1. **Lectures are long; cheap plans are short.** Otter's free plan stops each conversation at 30 minutes, and its Pro plan at 90 ([Otter pricing](https://otter.ai/pricing)). A 2-hour lecture does not fit.
2. **Prices are set for employers, not students.** Wholesale transcription costs $0.04 to $0.36 an hour (section 6), while a first paid plan costs $0.27 to $4.58 per transcribed hour (section 7).
3. **Bots are less and less welcome.** Universities restrict meeting bots (section 4), and lawsuits now target tools that record people who did not agree (section 6.3).
4. **The free options are gated.** They need a paid licence, a recent phone, a supported language or the right country (sections 6.2 and 7.4).
5. **Funded support may shrink.** England's DfE proposes to fund note-taking software through the DSA "only in exceptional circumstances", which would affect most students now recommended it (the DSA as a whole supported over 88,000 students in 2023/24) (section 6.4).

The result: students record lectures on tools that cut out halfway, pay work-tool prices, or go without, while the technology that would serve them is cheap and open.

## 3. Target audience and personas

The beachhead is lecture-heavy university students who own an ordinary laptop or phone, not a GPU workstation. Three adjacent niches share the same need and sharper constraints: UK disabled students losing funded software, multilingual students, and postgraduate researchers bound by data rules. Each segment below rests on evidence in section 4.

| Segment | Job to be done | Evidence of need | Why current tools fail them |
| --- | --- | --- | --- |
| **A. Lecture-heavy students (beachhead)**: undergraduate, part-time, law and medicine | Capture every 2–3 hour lecture, in person or online, and search it later | Students report 3-hour classes and running out of minutes ([Notta review](https://ca.trustpilot.com/review/notta.ai?page=5), [Otter review](https://www.trustpilot.com/review/otter.ai?stars=2)); a medical student describes "an overwhelming amount of audio and video" each week ([Apple Education Community](https://education.apple.com/story/250015342)) | Per-session caps of 30–90 min (Otter); student deals tied to .edu email addresses; local tools need a GPU |
| **B. Students in online classes** | Record a Meet, Zoom or Teams lecture without a bot | Universities block or prohibit third-party AI note-takers ([Virginia Tech](https://news.vt.edu/notices/it/2026/03/it-ai-meeting-assistants.html), [Temple](https://teaching.temple.edu/sites/teaching/files/media/document/Temple%20AI%20Notetaker%20Guidelines.pdf), [UW-Madison](https://kb.wisc.edu/helpdesk/news.php?id=13451)) | Bot-based tools get removed; botless tools are mostly priced for professionals ($8–$20 a month) |
| **C. Disabled students in England (time-sensitive)** | Replace note-taking software that DSA may stop funding | DSA supported over 88,000 students in 2023/24; the DfE proposes to fund note-taking software "only in exceptional circumstances" ([DfE consultation](https://consult.education.gov.uk/disabled-students-allowance-team/assistive-software-funded-through-disabled-student/supporting_documents/assistive_software_funded_through_dsa_consultation_march_2026pdf)) | Genio and Jamworks are free when DSA-funded and cost £12–£15 a month to buy individually; general tools like OneNote "were built for general productivity" ([BATA via Wonkhe](https://wonkhe.com/blogs/cutting-disabled-students-allowance-software-risks-a-postcode-lottery-for-students)) |
| **D. International and multilingual students** | Transcribe lecturers who switch languages, in the student's own language | Code-switched Hindi dropped by Zoom ([Zoom forum](https://devforum.zoom.us/t/zoom-cloud-recording-transcription-behavior-with-hindi-code-switched-audio/141709)); Greek not recognised by Notta ([review](https://www.trustpilot.com/review/notta.ai?stars=1)) | Otter supports 17 languages, with 14 more announced ([pricing](https://otter.ai/pricing)); Notta 58; student discounts often need a .edu address |
| **E. Postgraduate researchers** | Transcribe interviews without sending data to unapproved clouds | Auckland does not approve Otter, Fireflies or Rev for research data, but approves the Whisper-based Vibe or Buzz on a university-managed virtual desktop ([Auckland](https://www.auckland.ac.nz/en/research/research-resources/research-data/collect-analyse-research-data/transcription.html)) | Cloud tools fail ethics review; local apps need a capable computer or a university-hosted desktop |

### Personas

**Priya, second-year engineering student (segments A and D).** She has 16 hours of lectures a week, some taught partly in Hindi, and a mid-range laptop with no dedicated GPU. Her university blocks meeting bots on Zoom. Otter's 90-minute cap cuts her 2-hour lectures in half, and she cannot afford $16.99 a month. She needs every lecture captured whole, in both languages, without a bot, for a price she pays once a year.

**Tom, first-year history student with dyslexia (segment C).** He started university in 2026 and may not get DSA-funded note-taking software. He records seminars in person on his phone and online lectures in Chrome. He needs accurate transcripts he can search and listen back to, and he cannot spend £12 a month.

**Amara, PhD candidate (segment E).** She has 40 interviews of an hour each to transcribe. Her ethics approval rules out uploading audio to US-hosted AI services. Her university laptop cannot run large Whisper models at a usable speed. She needs a tool that her ethics board will accept, at a cost her grant covers.

The personas are composites built from the evidence above, not real people.

## 4. Customer pain points

Students' loudest complaint is caps that cut a lecture off mid-class; billing traps, banned meeting bots and accuracy come next. Evidence is from Trustpilot, App Store reviews, university IT notices, government consultations and technical forums. Reddit, G2 and Capterra blocked automated reading, and Trustpilot pages were read filtered to 1–2 stars, so the ranking shows how often a theme appears among complaints, not among all users. Reviewers are cited by role, country and date, not by name.

| # | Pain point | Evidence (short quotes) | Who feels it most |
| --- | --- | --- | --- |
| 1 | **Caps cut lectures short.** Per-session limits of 30–90 minutes, monthly minute caps and import limits | "limited to 90-minutes per session" … "my classes are 3hrs": college student, Notta, Oct 2024 ([Trustpilot](https://ca.trustpilot.com/review/notta.ai?page=5)) · "1200 minutes/mo isn't enough for me, even for part time schooling": student, Otter, Aug 2025 ([Trustpilot](https://www.trustpilot.com/review/otter.ai?stars=2)) · "cut the audio down into 30 minute chunks": TurboScribe user, Nov 2026 ([Trustpilot](https://www.trustpilot.com/review/turboscribe.ai?page=10)) | Students with 2–3 hour lectures |
| 2 | **Billing traps.** Auto-renewal, charges after a trial, refunds refused | "I needed this for school" … "billed 83 euros": student, Notta, Dec 2025 ([Trustpilot](https://www.trustpilot.com/review/notta.ai?stars=1)) · "My annual subscription renewed for $120" … "The refund was still refused": TurboScribe user, India, Sep 2026 ([Trustpilot](https://www.trustpilot.com/review/turboscribe.ai?stars=1)) | Students on small budgets |
| 3 | **Meeting bots get blocked.** Bots join uninvited, and universities ban them | Otter "joined their Google Meet without being invited": [Carleton College ITS](https://www.carleton.edu/ai/blog/an-uninvited-guest-what-you-should-know-about-otter-ais-notetaker/), Mar 2026 · Virginia Tech is "blocking these tools", naming Otter and Fireflies: [VT IT notice](https://news.vt.edu/notices/it/2026/03/it-ai-meeting-assistants.html), Mar 2026 · third-party AI note-takers "prohibited in all Temple-owned Zoom sessions": [Temple University guidelines](https://teaching.temple.edu/sites/teaching/files/media/document/Temple%20AI%20Notetaker%20Guidelines.pdf), 2024 · [UW-Madison](https://kb.wisc.edu/helpdesk/news.php?id=13451) blocks AI bot domains, from Oct 2024 | Students in online classes |
| 4 | **Accuracy in real classrooms.** Room audio, several speakers, jargon, other languages and code-switching | A phone on a desk "is unlikely to provide meaningful captions": [Millett, York University](https://www.edaud.org/assets/docs/1-article-21.pdf), 2021–22 · "Hindi words are frequently deleted": [Zoom developer forum](https://devforum.zoom.us/t/zoom-cloud-recording-transcription-behavior-with-hindi-code-switched-audio/141709), Feb 2026 · Free tools may be "weak with accents or specialist terminology": [BATOD, BAEA and NDCS](https://www.batod.org.uk/about-us/batod-baea-ndcs-dsa-assistive-software-consultation/), Jun 2026. Counter-evidence: a student praises TurboScribe on an Arabic–French lecturer ([Trustpilot](https://www.trustpilot.com/review/turboscribe.ai?page=2)) | International and multilingual students |
| 5 | **Editing and lost recordings** | "you shouldn't have to spend hours correcting a transcript": disabled law student, [Inside Higher Ed](https://www.insidehighered.com/node/154231), Jun 2024 · "my audio has been lost" … "after recording a 1.5 hour lecture": student, Genio, Sep 2026 ([Trustpilot](https://www.trustpilot.com/review/glean.co)) | Everyone, worst for disabled students |
| 6 | **Privacy and AI training on recordings** | Lecturers may refuse Otter because it "may utilise the recordings" to train: [University of Canterbury](https://www.canterbury.ac.nz/study/study-support-info/gen-ai-at-uc/gen-ai-tools-at-uc/ai-recording-and-transcription-tools) · Otter, Fireflies, Rev "are not University-approved" for research data; Whisper-based Vibe or Buzz are approved on a university-managed virtual desktop: [University of Auckland](https://www.auckland.ac.nz/en/research/research-resources/research-data/collect-analyse-research-data/transcription.html) | Researchers, journalists |
| 7 | **Disabled students are losing funded software** | England's DfE proposes to "fund note-taking software only in exceptional circumstances"; DSA supported "over 88,000 students" in 2023/24: [DfE consultation](https://consult.education.gov.uk/disabled-students-allowance-team/assistive-software-funded-through-disabled-student/supporting_documents/assistive_software_funded_through_dsa_consultation_march_2026pdf), Mar 2026 · "little evidence that these alternatives provide equivalent support": [British Dyslexia Association](https://www.bdadyslexia.org.uk/news/our-response-to-the-disabled-students-allowance-consultation-on-assistive-techonology), Jun 2026 | Disabled students in England from 2026/27 |
| 8 | **Local tools are slow without a GPU** | "A 2-minute MP3 takes 6 minutes to finish" on CPU: [faster-whisper issue #279](https://github.com/SYSTRAN/faster-whisper/issues/279) · Buzz's FAQ suggests Faster Whisper only on GPUs with "at least 6GB of VRAM": [Buzz FAQ](https://chidiwilliams.github.io/buzz/docs/faq) | Anyone without a GPU workstation |
| 9 | **Export and internet dependence** | "have not been able to export a single full transcript": Otter user, Nov 2025 ([Trustpilot](https://www.trustpilot.com/review/otter.ai?stars=1&page=3)) · Temple lists students "with spotty internet service" as a reason to provide notes | Students with weak connections |
| 10 | **Price itself** | "super expensive for the transcription quality": Otter user, Jan 2026 ([Trustpilot](https://www.trustpilot.com/review/otter.ai?stars=2)) · "I can't afford it anymore": student user, Transkriptor, Apr 2026 ([Trustpilot](https://uk.trustpilot.com/review/transkriptor.com?page=9)) | Students, casual users |

Two gaps in the evidence: no first-hand student complaint about battery drain or laptop speed was found, so pain point 8 rests on developer reports; and the DfE has not published its consultation response, which was due in autumn 2026.

## 5. Market research

The market is huge in people and small in money per person. There are about 269 million students in higher education worldwide, almost all of them now use AI, but few pay for it. Published market-size estimates disagree by more than twofold because each firm defines the market differently. Read them as direction, not as a number to plan on.

### 5.1 Who could use it

| Population | Figure | Source |
| --- | --- | --- |
| Higher-education students worldwide | 269 million (2024) | [UNESCO](https://www.unesco.org/en/articles/number-students-higher-education-more-doubled-20-years-inequalities-remain); UNESCO IESALC dates the same figure to 2023 ([IESALC](https://www.iesalc.unesco.org/en/articles/shaping-future-higher-education-launch-unescos-global-trends-report)) |
| Students studying abroad | Nearly 7.3 million (2023) | [UNESCO](https://www.unesco.org/en/articles/number-students-higher-education-more-doubled-20-years-inequalities-remain) |
| US students (fall 2024) | 19,659,633, of whom 16,385,717 undergraduates | [NCES Digest table 311.15](https://nces.ed.gov/programs/digest/d25/tables/dt25_311.15.asp) |
| US students taking at least one online course (fall 2024) | 54.7% (26.5% fully online, 28.2% some) | [NCES Digest table 311.15](https://nces.ed.gov/programs/digest/d25/tables/dt25_311.15.asp) |
| US undergraduates reporting a disability | 21% (2019–20) | [NCES](https://nces.ed.gov/fastfacts/display.asp?id=60) |
| International students in the US | 1,146,163 (2025/26), down 3% | [IIE Open Doors](https://www.iie.org/news/u-s-colleges-and-universities-host-1-1m-international-students-in-2025-2026-school-year/) |
| UK enrolments | 2,863,180 (2024/25); 24% from abroad | HESA, via [ACA summary](https://aca-secretariat.be/newsletter/hesa-publishes-first-release-of-2024-25-uk-student-data/) (HESA's page blocked automated reading) |
| EU tertiary students | 19.1 million (2024) | [Eurostat](https://ec.europa.eu/eurostat/statistics-explained/index.php?title=Tertiary_education_statistics) |
| India higher-education enrolment | 4.50 crore, about 45 million (2023–24) | AISHE, via [Careers360](https://news.careers360.com/union-ministry-of-education-aishe-2022-23-24-report-higher-education-ger-heis-enrolment-female-ger-stem-students-enrolments) |
| Students supported by DSA (England) | Over 88,000, costing £203m (2023/24) | [DfE consultation document](https://consult.education.gov.uk/disabled-students-allowance-team/assistive-software-funded-through-disabled-student/supporting_documents/assistive_software_funded_through_dsa_consultation_march_2026pdf) |

The online-lecture path alone reaches a large group: 16,385,717 US undergraduates × 54.6% taking an online course ≈ 8.95 million people in fall 2024 (NCES counts 8,951,854).

### 5.2 Students use AI, but few pay for it

&#91;embedded content: HEPI Student Generative AI Surveys 2025 and 2026 · about 1,000 full-time UK undergraduates each year\]

The global picture is similar. The Digital Education Council's 2024 survey found "86% of students already incorporate AI into their studies", 54% weekly, using 2.1 tools on average ([DEC](https://www.digitaleducationcouncil.com/post/how-students-use-ai-the-evolving-relationship-between-ai-and-higher-education)). HEPI also reports "a growing digital divide in AI use" ([HEPI 2025](https://www.hepi.ac.uk/2025/02/26/student-generative-ai-survey-2025/)).

Paying is the exception. At one US college, "only 11.3 percent of AI users pay for any AI service" ([Contractor and Reyes, 2025](https://arxiv.org/html/2508.00717v1)). Paying students do exist: Turbo AI says it has 5 million users, and "Students pay about $20 a month for the product" ([TechCrunch](https://techcrunch.com/2025/10/23/20-year-old-dropouts-built-ai-notetaker-turbo-ai-to-5-million-users)). No source found breaks out how much students spend on software overall.

### 5.3 Published market sizes

| Segment | Estimates (publisher) |
| --- | --- |
| Speech and voice recognition | $9.66B (2025) to $23.11B (2030), 19.1% a year ([MarketsandMarkets](https://www.marketsandmarkets.com/PressReleases/speech-voice-recognition.asp)); $17.74B (2024) to $147.08B (2035), 21.2% a year ([Market Research Future](https://www.marketresearchfuture.com/reports/speech-recognition-market-1815)) |
| Speech-to-text APIs | $3.8B (2024) to $8.6B (2030), 14.1% a year ([Grand View Research](https://www.grandviewresearch.com/industry-analysis/speech-to-text-api-market-report)) |
| AI transcription | $4.5B (2024) to about $19.2B (2034), 15.6% a year ([Market.us](https://market.us/report/ai-transcription-market/)) |
| AI meeting assistants | $3.47B (2025) to $21.48B (2033), 25.8% a year (Grand View Research, via [GII](https://www.giiresearch.com/report/grvi2017893-ai-meeting-assistant-market-size-share-trends.html)); $3.50B (2025) to $34.28B (2035), 25.62% a year ([Market Research Future](https://www.marketresearchfuture.com/reports/ai-meeting-assistants-market-12218)) |
| Lecture capture systems | $13.2B (2025) to $82B (2032), 29.8% a year ([Research and Markets](https://www.researchandmarkets.com/r/qwc0sa)); $17.44B (2026) to $59.39B (2031), 27.77% a year ([Mordor Intelligence](https://www.mordorintelligence.com/industry-reports/lecture-capture-systems-market)) |

All these figures measure spending by companies and institutions. Lecture-capture totals probably include hardware and services. None breaks out what students pay for themselves, so Myna's opportunity has to be sized bottom-up from students, as in 5.1, not top-down from these reports.

## 6. Industry landscape

Transcription itself has become a commodity. Open Whisper models are free to run, and hosted APIs sell an audio hour for 4 to 36 cents. The margin is in the apps on top. Meanwhile the big platforms are folding note-taking into their suites, and the rules on recording are tightening.

### 6.1 Value chain

&#91;embedded content: Vendor list prices read in December 2026 · per-minute prices × 60 · Notta = $8.17 a month for 30 hours\]

| Layer | Who | What it means for Myna |
| --- | --- | --- |
| **Models** | On the [Open ASR Leaderboard](https://huggingface.co/spaces/hf-audio/open_asr_leaderboard) (v1.18.2, 9 Dec 2026), proprietary yoob-asr-pro-v1 leads at 4.47% average word error rate, then Zoom Scribe v2.1 Pro at 4.87%. Open-weight models are close behind: Cohere Transcribe 2.0 scores 4.97%, ahead of Otter speech-v3.1 at 5.21%. Whisper large-v3 scores 8.24% and large-v3-turbo 8.75%. | Whisper is free and good enough for study notes, but newer models, open and proprietary, score better on this benchmark, Otter's among them. The newer open models' licences need checking before use. |
| **Hosted APIs** | Groq, AssemblyAI, OpenAI, ElevenLabs, Deepgram (chart above) | Cheap overflow capacity, with no lock-in |
| **Meeting-bot infrastructure** | [Recall.ai](https://www.recall.ai/pricing) $0.50/h plus $0.15/h transcription; [Meeting BaaS](https://www.meetingbaas.com/en/pricing) from $0.35/h; open-source [Vexa](https://github.com/Vexa-ai/vexa) and [Attendee](https://github.com/attendee-labs/attendee) | The most expensive layer per hour. Capturing in the browser avoids it. |
| **Apps and distribution** | Section 7; Chrome Web Store; app stores; university disability services and the DSA product list in England | Where prices are set and where students find tools |

The leaderboard's test sets have changed over time, so these error rates may not compare with older published figures.

### 6.2 Platforms bundle notes, but behind a licence or a device

- **Google.** Gemini's "Take notes for me" now works in person, but in education only with the Google AI Pro for Education add-on ([Workspace Updates](https://workspaceupdates.googleblog.com/2026/08/take-notes-with-me-for-in-person-meetings-is-now-available.html)). Google is winding down the Meet Media API and will "permanently turn down its endpoints on January 15, 2027" ([Meet release notes](https://developers.google.com/workspace/meet/release-notes?hl=en)). The Meet REST API, which fetches recordings and transcripts after a meeting, continues.
- **Zoom.** Summaries "remain built into Zoom Workplace products at no additional cost with paid accounts" ([Zoom](https://www.zoom.com/en/blog/what-is-an-ai-companion-for-work/)); the free Basic plan limits AI to summaries of 3 meetings a month ([Zoom Workplace Pro](https://www.zoom.com/en/products/collaboration-tools/zoom-workplace-pro/)).
- **Microsoft.** Intelligent recap needs Teams Premium, and AI notes need a Copilot licence ([Microsoft Learn](https://learn.microsoft.com/microsoftteams/copilot-ai-agents-overview)).
- **Apple.** The iOS 26 SpeechAnalyzer is "good for long-form and distant audio, such as lectures" ([WWDC25](https://developer.apple.com/videos/play/wwdc2025/277/)). Notes transcription needs an iPhone 12 or later ([Apple](https://support.apple.com/guide/iphone/record-and-transcribe-audio-iphbe11247b5/ios)).
- **Browsers.** Whisper runs in the browser on WebGPU, which had about 85% global support in March 2026 ([Hugging Face](https://huggingface.co/docs/transformers.js/guides/webgpu)).

### 6.3 Money and lawsuits, last two years

| Date | Event |
| --- | --- |
| Mar 2025 | Otter passes $100M annual recurring revenue, with fewer than 200 staff ([Otter](https://otter.ai/blog/otter-ai-breaks-100m-arr-barrier-and-transforms-business-meetings-launching-industry-first-ai-meeting-agent-suite)) |
| Jun 2025 | Fireflies valued at over $1B; profitable since 2023 ([Fireflies](https://fireflies.ai/blog/fireflies-1-billion-valuation/)) |
| Mar 2026 | Granola raises $125M at a $1.5B valuation ([TechCrunch](https://techcrunch.com/2026/03/25/granola-raises-125m-hits-1-5b-valuation-as-it-expands-from-meeting-notetaker-to-enterprise-ai-app/)) |
| Aug 2026 | Court lets the core wiretap and privacy claims against Otter proceed, in *In re Otter.ai Privacy Litigation* ([order](https://storage.courtlistener.com/recap/gov.uscourts.cand.454675/gov.uscourts.cand.454675.68.0.pdf); [Baird Holm](https://www.bairdholm.com/blog/core-privacy-claims-against-ai-note-taking-platform-survive-dismissal/)) |
| Sep 2026 | Superhuman, formerly Grammarly, acquires Fathom ([Superhuman](https://blog.superhuman.com/superhuman-acquires-fathom/)) |
| Oct 2026 | Otter takes $320M in non-dilutive financing and reports 40 million users ([TechCrunch](https://techcrunch.com/?p=3179152)) |

### 6.4 Rules that shape demand

- **Recording consent.** US federal law needs one party's consent; "about 11 states" require all parties ([RCFP](https://www.rcfp.org/introduction-to-reporters-recording-guide/)). University rules can be stricter. [Syracuse](https://policies.syr.edu/policies/academic-rules-student-responsibilities-and-services/classroom-recording-policy/) treats AI transcription as recording that needs advance permission. [SMU](https://www.smu.edu/policy/2-academic-affairs/2-27-audio-video-recording-in-academic-settings) applies its rules even where state law allows one-party consent. [Glasgow](https://www.gla.ac.uk/myglasgow/policy/recording-teaching/guide/) bars uploading recordings to AI tools without permission. [Dundee](https://www.dundee.ac.uk/corporate-information/policy-and-guidelines-recording-lectures), by contrast, lets all students audio-record lectures for personal study.
- **Accessibility law.** The US ADA Title II web rule will apply to large public bodies, including public colleges, from 26 April 2027, and to smaller ones from 26 April 2028 ([Federal Register](https://www.govinfo.gov/content/pkg/FR-2026-04-20/html/2026-07663.htm)). The European Accessibility Act took effect on 28 June 2025 ([AccessibleEU](https://accessible-eu-centre.ec.europa.eu/content-corner/news/eaa-comes-effect-june-2025-are-you-ready-2025-01-31_en)). Both put the duty on institutions, which favours captioning vendors over student tools.
- **DSA (England).** The DfE proposes to fund note-taking software "only in exceptional circumstances"; its decision was still unpublished in December 2026 ([DfE](https://www.gov.uk/government/consultations/assistive-software-funded-through-disabled-students-allowance)).
- **GDPR.** The EDPB holds that "voice data is inherently biometric personal data"; using voice to uniquely identify a person needs an Article 9 exception as well as a legal basis; whether unnamed speaker labels count needs legal advice ([EDPB Guidelines 02/2021](https://www.edpb.europa.eu/system/files/2021-07/edpb_guidelines_202102_on_vva_v2.0_adopted_en.pdf)).

## 7. Competitor analysis

The closest match to a lecture-heavy student today is Notta: 30 hours a month, 5-hour recordings, a botless tab recorder and uploads for $8.17 a month billed yearly, with 50% off annual plans for students. Most others fail on at least one of price, session length, or how audio is captured. Prices are in USD unless marked, from vendor pages read on 2 December 2026; third-party sources are labelled.

&#91;embedded content: Vendor pricing pages read 2–11 Dec 2026 · Otter without its 20% .edu discount · Descript's annual label inferred from the page\]

At full use, entry plans cluster at $0.27–$0.60 an hour; plans sold as unlimited cost $8–$20 a month. Happy Scribe, left off the chart, counts only uploads against its allowance: recordings are unlimited on every plan, capped at 45 minutes each on Free and 90 on Basic, with no cap on Pro ($19 a month billed yearly). Unused allowance makes the real cost per hour higher.

### 7.1 Hosted transcription and AI note-takers

| Product | Cheapest paid plan | Included per month | Session or file cap | Student offer | How audio gets in |
| --- | --- | --- | --- | --- | --- |
| [Otter](https://otter.ai/pricing) | Pro $16.99 monthly, $8.33 billed yearly | 1,200 min; 10 imports | 90 min per conversation | 20% off with a .edu email ($6.67/mo yearly) | Meeting bot, desktop capture without a bot, Chrome extension, mobile, uploads |
| [Fireflies](https://guide.fireflies.ai/articles/9606045468-fireflies-billing-terms) | Pro $18, $10 billed yearly | Transcription "with unlimited usage"; 8,000 min of storage in total ([Pro features](https://guide.fireflies.ai/articles/1092250300-learn-about-fireflies-pro-tier-features)) | 2 h per meeting | None found | Meeting bot, Chrome extension without a bot, mobile, uploads |
| [Notta](https://www.notta.ai/en/pricing) | Pro $8.17 billed yearly ($97.99) | 1,800 min | 5 h per recording | [50% off yearly](https://www.notta.ai/education-plan) for edu domains or with a student ID | Meeting bot, botless desktop, Chrome extension for any tab, mobile, YouTube, uploads |
| TurboScribe | Unlimited $20, $10 billed yearly ([TurboScribe](https://turboscribe.ai/pricing)) | "No caps on overall usage" | 10 h or 5 GB per file | None found | Uploads and links only |
| [VexaScribe](https://vexascribe.com/pricing) | Starter $2, monthly only | 200 min | No length limit | None | Uploads, links, meeting bot (3 min of allowance per meeting minute) |
| [Rev](https://www.rev.com/pricing) | Essentials $29.99, $25.49 billed yearly | 5,000 AI min | Not stated | None | Uploads, URLs, mobile recorder; humans at $1.99/min |
| [Sonix](https://sonix.ai/pricing) | Core $25, or $10 per hour pay-as-you-go | 5 h | Not stated | [20% off for life](https://sonix.ai/discounts) with .edu | Uploads |
| Happy Scribe | Basic $17, $8.50 billed yearly ([Happy Scribe](https://www.happyscribe.com/pricing)); Pro $29, $19 billed yearly | Unlimited recordings; 120 min of uploads | 90 min per recording (Free: 45 min; Pro: none) | None found | Meeting bot, mobile app for in-person, web recorder, uploads and links |
| [Descript](https://www.descript.com/pricing) | Hobbyist $24, $16 billed yearly | 10 media hours | Not stated | [EDU plan](https://help.descript.com/billing-payments-plans/nfp-edu): $12, or $8 billed yearly | Uploads, recording |
| Trint | Starter $80 per seat, $52 billed yearly ([Trint notice, Feb 2024](https://trint.com/de/p/landing/changes-to-trint-packaging-february-2024-usd)) | 7 files per seat ([Sonix summary](https://sonix.ai/resources/trint-pricing.md)) | Not stated | Not stated | Live, desktop, mobile |

VexaScribe states it runs ["Hosted OpenAI Whisper Large-v3"](https://vexascribe.com/); TurboScribe says it is ["Powered by Whisper"](https://turboscribe.ai/). No other vendor here names its model.

### 7.2 Student study tools

| Product | Price | Allowance | Student or institution route | Capture | Beyond transcripts |
| --- | --- | --- | --- | --- | --- |
| [Genio](https://genio.co/pricing/individuals) (formerly Glean, [renamed Jun 2025](https://genio.co/blog/rebranding-genio-journey-unlock-better-learning)) | From £12/mo; yearly from £144 | Not stated | [Free via UK DSA](https://genio.co/pricing/get-genio-free) or the institution | Mic and screen audio, in person or online | AI outlines, Quiz Me |
| [Coconote](https://coconote.app/upgrade) | $119/yr | "Unlimited" | None stated | Record, upload | Quizzes, flashcards, practice exams |
| [Turbo AI](https://apps.apple.com/us/app/6502794561) (formerly Turbolearn) | $7.49–$19.99/mo (App Store prices) | Not stated | None stated | Record, upload, YouTube | Flashcards, quizzes |
| [StudyFetch](https://apps.apple.com/us/app/studyfetch-make-learning-easy/id6663574866) | $19.99/mo or $96/yr | Not stated | Enterprise contact only | Live recording, upload, YouTube | AI tutor, practice tests |
| [Knowt](https://knowt.com/plans) | $7.99/mo billed yearly ($95.99), $24.99 monthly | Free plan: 1 AI summary/mo ([help](https://help.knowt.com/en/articles/16905163-what-s-included-in-the-free-plan-for-students)) | None stated | Live mic, upload | Flashcards, tests |
| [Mindgrasp](https://apps.apple.com/us/app/mindgrasp/id1638182014) | Scholar $99.99/yr | 5 h/mo in the browser ([Toolradar](https://toolradar.com/tools/mindgrasp/pricing), third party) | None stated | Record, upload, Chrome extension | Flashcards, quizzes |
| [Jamworks](https://www.jamworks.com/pricing) | £14.99/mo | "Unlimited access to all AI features" | [Sold through DSA](https://www.jamworks.com/news/jamworks-notes-50-dsa-price-reduction) | Lecture recording, live captions | Flashcards, tutor |
| [Notability](https://notability.com/pricing) | Pro $79.99/yr for unlimited live transcription; App Store prices differ | Plus: "limited audio transcription" | Schools only | In-app mic | Summaries, quizzes |
| [Goodnotes](https://goodnotes.com/pricing) | Pro $35.99/yr; AI Pass +$9.99/mo | Free plan: 20 min of recording | Free for K-12 schools | In-app mic; [on-device or cloud](https://www.goodnotes.com/blog/record-and-transcribe-meetings-on-ipad) | AI summaries |
| [Ava](https://ava.me/pricing) | Community $9.99–$14.99/mo | 3 premium hours, then basic captions | Organisations sponsor it | Mobile, web, desktop | Human captions |

### 7.3 Botless meeting recorders

| Product | Cheapest paid plan | Allowance | Capture | Student offer |
| --- | --- | --- | --- | --- |
| [Tactiq](https://tactiq.io/pricing) | Pro $8 billed yearly | Unlimited transcripts | Chrome extension for Meet, Zoom, Teams | Education plan on application |
| [RecordMeeting](https://recordmeeting.com/pricing) | Pro $9 billed yearly | Unlimited; 6 h per recording | Browser tab, Mac app | None |
| [MeetWave](https://meetwave.io/pricing) | Pro $16, $11 billed yearly | 40 h | Chrome tab, Windows system audio; transcribed on its servers | None |
| [Scribbl](https://scribbl.co/pricing) | Pro $20, $13 billed yearly | Unlimited | Chrome for Meet; desktop app for Zoom and Teams | None |
| [Bluedot](https://www.bluedothq.com/pricing) | Basic $14 or $18 (billing period not labelled) | Unlimited; 1 h per recording | Browser, desktop, mobile | None |
| [Granola](https://www.granola.ai/pricing) | Business $14 | Unlimited | Device audio; mobile for in-person | [Free for 12 months](https://www.granola.ai/students) in the US, UK and Canada |
| [TranscribeAudio](https://transcribe-audio.com/pricing) | Starter $9 | 2 h (Pro: 10 h for $12.67 billed yearly) | Any browser tab | None |
| Kai for Chrome ([Morgen](https://www.morgen.so/blog-posts/how-to-transcribe-google-meet)) | Free | No caps stated | Tab audio; Whisper Base runs on the device via WebGPU or WebAssembly; English only; no speaker labels | Free for all |

**How Myna differs from Granola.** Granola is a well-funded botless tool that now markets itself to students: "Capture every lecture" ([Granola](https://www.granola.ai/students)). But it writes AI notes for meetings rather than transcribing recordings, so the overlap with Myna is narrower than it looks. Granola facts below are from its own pages, read 11 Dec 2026.

|  | Granola | Myna (proposed) |
| --- | --- | --- |
| Main output | AI-enhanced notes; the transcript feeds them | The full transcript: timestamps, speaker labels, SRT/VTT subtitles, search across a term |
| How audio gets in | Live device audio on desktop, a mobile app for in person, started manually each time ([security](https://www.granola.ai/security)) | Phone, Chrome tab capture, and uploads or links to existing recordings |
| Audio afterwards | On desktop, audio "is transcribed in real time and is not stored" | Deleted from the server; students can keep a copy on their own device to listen back |
| Where it runs | Cloud only: Deepgram and AssemblyAI transcribe, OpenAI and Anthropic summarise | Hosted Whisper, or the free desktop app fully offline |
| Model training | Outside Enterprise, "trains on anonymized data by default"; users can opt out | Never trains on recordings |
| Languages | 31 on desktop, 17 on mobile | Whisper's 99, with accuracy varying by language |
| Student price | 12 months of Business free in the US, UK and Canada, then $14 a month; the free plan keeps notes for 30 days ([pricing](https://www.granola.ai/pricing)) | Any country, priced for students (pricing is outside this document) |

Granola is stronger on AI notes, chat across meetings, team features and a free year for students in its three countries. Against it, Myna's case rests on uploads, listening back, offline use and languages. Its clearest openings are students in other countries, multilingual and recorded lectures, and settings that restrict cloud tools.

### 7.4 Free or bundled options a student may already have

| Option | What a student actually gets |
| --- | --- |
| [Google Meet transcripts](https://support.google.com/meet/answer/12849897) | Only on Education Plus or Teaching and Learning; off by default for student licences |
| [Gemini "Take notes for me"](https://workspaceupdates.googleblog.com/2026/07/new-google-meet-take-notes-for-me-settings-for-admins-and-end-users.html) | Education needs the [AI Pro for Education add-on](https://knowledge.workspace.google.com/admin/generative-ai/workspace-with-gemini/ai-pro-for-education), $20–$24 per user a month, 18+ only; in-person notes since [Aug 2026](https://workspaceupdates.googleblog.com/2026/08/take-notes-with-me-for-in-person-meetings-is-now-available.html); US college students can claim Google AI Pro free for a year, and students in 140+ other markets AI Plus, until 31 Dec 2026 ([Google](https://blog.google/innovation-and-ai/products/gemini-app/student-offer-google-ai/)) |
| [Zoom](https://zoom.us/pricing) | Free plan: 40-minute meetings, 3 AI summaries a month; transcripts from Pro at $14.16–$16.99 |
| [Microsoft Teams](https://learn.microsoft.com/microsoftteams/manage-meeting-recording-options) | A1 licences cannot record and transcribe meetings automatically; Copilot in Teams is a [paid add-on](https://learn.microsoft.com/en-us/microsoft-365/education/guide/1-addons/addons-copilot) |
| [Word Transcribe](https://support.microsoft.com/en-us/office/transcribe-your-recordings-7fc2efec-245e-45f0-b053-2a97531ecf57) | 300 minutes of uploads a month with Microsoft 365 |
| [Apple Notes and Voice Memos](https://support.apple.com/en-jo/guide/iphone/iphbe11247b5/ios) | Free on iPhone 12 or later and Apple-silicon Macs; 10 languages |
| [Pixel Recorder](https://support.google.com/pixelphone/answer/16267698) | Free on Pixel phones; real-time in 15 languages on Pixel 6 or later |
| University captioning | [Echo360](https://support.echo360.com/hc/en-us/articles/360035406171-Automatic-Speech-Recognition-ASR-Service-for-Media-Transcription) sells ASR as an hour allocation that switches off when used up; [Panopto](https://www.panopto.com/pricing/) includes auto-captions in enterprise agreements; [Verbit](https://verbit.ai/edu-subscription/) sells annual captioning by student-count tier |

## 8. Gaps in the market

The market is crowded, but each zone leaves students with a trade-off: meeting tools are priced per seat for work, upload tools miss live lectures, study apps add features students may not need, and free options are gated by licence, device or language. Notta comes closest to closing the gap, at $8.17 a month billed yearly.

&#91;embedded content: Market map · products from section 7, grouped by what they are built for\]

| Gap | Evidence | Closest today |
| --- | --- | --- |
| **1. Whole lectures at a student price** | Otter Pro stops at 90 min per conversation and 1,200 min a month; Bluedot Basic at 1 h per recording; Fireflies at 2 h per meeting. Tools with multi-hour sessions cost $9–$20 a month (section 7). | Notta (5 h); RecordMeeting (6 h, meetings only) |
| **2. One tool for every lecture format**: in the room, online, and recordings | Botless recorders mostly cover meeting sites only (Tactiq, Scribbl); upload tools have no live capture (TurboScribe). | Notta |
| **3. Student pricing that does not depend on where you study** | Otter ties its discount to a .edu email; Granola's free year covers the US, UK and Canada only; Google's free AI Pro year is US-only (students in 140+ other markets get AI Plus instead), and both offers end 31 Dec 2026. | Notta (edu domain or student ID) |
| **4. Billing that fits a term** | Billing traps are the most common complaint (section 4). Plans read are weekly, monthly or yearly; none is sold by term or semester. | None |
| **5. Privacy, with a local option** | Otter trains on recordings, per its statement to the [Freedom of the Press Foundation](https://freedom.press/digisec/blog/how-secure-are-journalists-favorite-transcription-tools/); universities restrict cloud tools (section 4). Local options are English-only Whisper Base (Kai) or run best on a GPU with at least 6 GB of VRAM ([Buzz FAQ](https://chidiwilliams.github.io/buzz/docs/faq)). | None that pairs cloud and local |
| **6. Languages and code-switching** | Otter supports 17 languages, with 14 more and a language-switching mode announced in Nov 2026 ([Otter](https://otter.ai/blog/otter-ai-announces-its-biggest-multilingual-leap-yet-27-new-languages-and-multilingual-capabilities)); Granola 31 on desktop and 17 on mobile ([docs](https://docs.granola.ai/help-center/customising-granola/multi-language)); Notta 58; Whisper-based VexaScribe 99. | Whisper-based upload tools |
| **7. Disabled students outside DSA funding** | If the DfE proposal stands, students in England would pay Genio's £12 or Jamworks' £14.99 a month themselves. | Genio |

No single competitor fills gaps 4 and 5, and only Notta covers gaps 1 to 3 together. That makes Notta the benchmark Myna must beat on price, privacy and language coverage.

## 9. Where to innovate: Doblin's Ten Types

Doblin's framework asks companies to "look beyond product innovation" ([Deloitte](https://www.deloitte.com/us/en/services/consulting/services/gx-innovation-doblin-consulting-services.html)). It groups ten types of innovation into Configuration, Offering and Experience ([Keeley et al., *Ten Types of Innovation*, Wiley 2013](https://www.wiley.com/en-us/shop/general-introductory-business-management/ten-types-of-innovation-the-discipline-of-building-breakthroughs-p-9781118504246)). The product itself is easy to copy: everyone runs Whisper or something like it. So Myna's room to stand apart is in how it is built, sold and supported.

| Type | What competitors do (sections 4 and 7) | Myna's move |
| --- | --- | --- |
| **Configuration** |  |  |
| Profit model | Monthly or yearly seats with minute caps; auto-renewal is the top complaint | Charge for what students use, by the academic term: prepaid hours that roll over, nothing to forget to cancel over the summer, and a free local app for anyone with a GPU |
| Network | Bots and integrations built for workplaces | Open-source desktop Myna as the community and trust base; work with disability services and student unions as channels, not as buyers |
| Structure | Venture-funded teams; bot fleets on rented cloud | One owned GPU server, open models and no bot fleet, keeping the cost per hour near the wholesale floor in section 6 |
| Process | Bot joins the call, audio streams to the cloud | Capture and compress on the device, batch jobs on a shared GPU, distilled models for English, overflow to the cheapest API (section 10) |
| **Offering** |  |  |
| Product performance | Sessions capped at 30–90 min on cheaper plans; few languages | Whole lectures; Whisper's 99 languages (accuracy varies by language; mixed-language lectures still to be tested); speaker labels and subtitles |
| Product system | Separate tools for meetings, uploads and study | One library across phone, Chrome extension, uploads and the desktop app, in the same transcript format |
| **Experience** |  |  |
| Service | Hard-to-cancel plans; support built for businesses | Term reminders before any charge, one-click pause, and plain microphone guidance for lecture halls |
| Channel | Paid ads, app stores, workplace sales | Chrome Web Store, GitHub, course group chats, disability advisers |
| Brand | "AI meeting assistant" | The private, honest note-taker: audio deleted after transcription, never used for training, accuracy claims stated plainly |
| Customer engagement | Meeting summaries and action items | A searchable library by course across the term, plus exam-time review |

Doblin's own material says product performance is "often the easiest for competitors to copy" and that the other types "can be combined for a more competitive advantage" ([Deloitte Digital](https://www.deloittedigital.com/us/en/capabilities/creative-experience-design/applied-design-innovation/ten-types.html); [Deloitte](https://www.deloitte.com/us/en/services/consulting/services/gx-innovation-doblin-consulting-services.html)). For Myna, the hardest-to-copy combination is profit model + structure + process: term pricing that only works because the cost base is low. A funded rival can match a feature, but matching that cost base would mean dropping its bot fleet and seat pricing.

*Note:* type names and groups follow Doblin's own [Ten Types page](https://www.deloittedigital.com/us/en/accelerators/ten-types.html), which places Service under Experience. [Toolshero](https://www.toolshero.com/innovation/doblins-10-types-of-innovation/) places it under Offering; [Mindtools](https://www.mindtools.com/as67pbm/doblins-10-types-of-innovation/) agrees with Doblin.

## 10. Product concept: Myna for people without a GPU

Hosted Myna keeps capture on the device the student already has and moves the one expensive part, the GPU, to a shared server. No bot joins the lecture, and nothing heavy runs on the student's laptop. The transcription engine is the one desktop Myna already ships: faster-whisper, sherpa-onnx speaker labels and subtitle export.

&#91;embedded content: Proposed hosted pipeline · 3 capture paths, 4 steps, plus the existing local app\]

### What the student gets

1. **Every lecture format in one place**: the phone or laptop microphone in the room, a Chrome extension that records the lecture tab (Meet, Zoom or Teams on the web, YouTube, LMS video), and uploads or links.
2. **No bot to ask permission for.** The extension records what the student already hears, so nothing is blocked by university bot bans (section 4).
3. **Whole lectures.** Sessions are as long as the lecture; nothing cuts off at 30 or 90 minutes.
4. **Many languages.** Whisper large-v3-turbo covers 99 languages, "at the expense of a minor quality degradation" against large-v3 ([model card](https://huggingface.co/openai/whisper-large-v3-turbo)). English lectures can use distil-large-v3, which its authors call "6.3x faster than large-v3", though Myna's SPEC.md assumes only about 2× ([model card](https://huggingface.co/distil-whisper/distil-large-v3)).
5. **Outputs Myna already makes**: plain text, SRT and VTT subtitles, speaker labels, plus search across lectures.
6. **Privacy by default.** Audio is deleted from the server after transcription and never used for training; students can keep a copy on their own device to listen back. Anyone with a GPU can use the free desktop Myna instead, fully offline.

### Cost basis

The running cost is low enough to price for students. Figures are list prices read on 2 Dec 2026 or Myna's own measurements:

| Item | Figure | Source |
| --- | --- | --- |
| Hosted Whisper large-v3-turbo | $0.04 per audio hour | [Groq model page](https://console.groq.com/docs/model/whisper-large-v3-turbo) |
| Hosted Whisper large-v3 | $0.111 per audio hour | [Groq model page](https://console.groq.com/docs/model/whisper-large-v3) |
| Myna large-v3 on a GTX 1660 Ti | 6–10 minutes per audio hour (design target, not yet measured) | Myna SPEC.md |
| Dedicated GPU server (RTX PRO 4000, 24 GB) | €214 a month plus €209 setup, excl. VAT; Helsinki only | [Hetzner GPU servers](https://www.hetzner.com/dedicated-rootserver/matrix-gpu/) |
| App server (4 vCPU, 8 GB) | €8.99 a month, excl. VAT; listed as currently unavailable | [Hetzner Cloud](https://www.hetzner.com/cloud/cost-optimized/) |
| Audio storage | First 10 GB-month free, then $0.0185 per GB-month for new accounts from 1 Jan 2027 | [Cloudflare R2](https://developers.cloudflare.com/r2/pricing/) |
| Payments and global sales tax | 5% + 50¢ per transaction, as merchant of record | [Paddle](https://www.paddle.com/pricing) |

Audio compressed to 64 kbps Opus takes 28.8 MB an hour (64 kbit/s × 3,600 s), so a 2-hour lecture uploads as about 58 MB.

### Not yet measured

Four numbers decide server capacity and must be measured before launch: large-v3 speed on Myna's own GPU, for which SPEC.md gives only a target; large-v3-turbo and distil-large-v3 speed with batching on Myna's own GPU; sherpa-onnx diarisation speed on a server CPU; and the extension's CPU and battery use on a low-end laptop.

## 11. Risks and mitigations

The biggest risks are legal and competitive, not technical: recording consent, voice-data law, and a well-funded rival or platform matching the price. Each has a design answer that costs little if built in from the start.

| Risk | Evidence | Mitigation |
| --- | --- | --- |
| **Recording without consent** | Brewer v. Otter.ai, now In re Otter.ai Privacy Litigation in N.D. California, alleges Otter "deceptively and surreptitiously" records conversations ([KPBS/NPR](https://www.kpbs.org/news/science-technology/2025/08/15/class-action-suit-claims-otter-ai-secretly-records-private-work-conversations), Aug 2025); in August 2026 the court let the core claims proceed (section 6.3). Universities set their own rules on recording lectures (section 4). | Recording starts only on the student's tap; a reminder to follow the course's recording policy; recordings private to the student; no auto-join, ever |
| **Voice data treated as biometric** | Cruz v. Fireflies.AI alleges illegal collection of "biometric voice data" under Illinois BIPA ([Data Privacy + Security Insider](https://www.dataprivacyandsecurityinsider.com/2025/12/lawsuit-alleges-fireflies-ai-corp-illegally-collects-biometric-data-from-virtual-meetings/), Dec 2025) | Speaker embeddings used only during a job and never stored; no named voice profiles; audio deleted after transcription |
| **Price matched by a funded rival** | Otter raised $320M in non-equity financing in Oct 2026 ([SiliconANGLE](https://siliconangle.com/2026/10/20/otter-ai-raises-320m-in-funding-for-its-ai-meeting-assistant/)); Fireflies reports a valuation above $1B ([Fireflies](https://fireflies.ai/blog/fireflies-1-billion-valuation/)) | Keep the lowest cost base (own GPU, open models, no meeting bots); compete where funded rivals do not: a free local version, privacy and languages |
| **Platforms bundle it free** | Gemini notes now work in person ([Google](https://workspaceupdates.googleblog.com/2026/08/take-notes-with-me-for-in-person-meetings-is-now-available.html)); US college students get a free AI Pro year, and students in 140+ other markets a free AI Plus year, until 31 Dec 2026 ([Google](https://blog.google/innovation-and-ai/products/gemini-app/student-offer-google-ai/)) | Target what bundles gate out: under-18s, students without the right licence or outside the offer countries, uploads, subtitles, and non-Google lecture platforms |
| **Accuracy in lecture halls** | A phone on a desk "is unlikely to provide meaningful captions" ([Millett](https://www.edaud.org/assets/docs/1-article-21.pdf)) | Prefer the lecture tab or the university's own recording when one exists; show microphone guidance in the app; let students fix and re-run sections |
| **Overselling accessibility** | Echo360 says its own ASR "is unlikely to meet the accuracy levels required for closed captions" ([Echo360](https://support.echo360.com/hc/en-us/articles/360035406171-Automatic-Speech-Recognition-ASR-Service-for-Media-Transcription)) | Market Myna as a study aid, never as compliant captioning |
| **Dependence on one hosted API** | Hosted prices can change; overflow relies on a third party | Run Myna's own GPU as the main worker; keep at least two hosted Whisper providers as overflow |
| **Chrome changes or Web Store rejection** | The online-lecture path depends on browser tab-capture APIs and store review | Keep the phone and upload paths independent of the extension; follow store policy on clear recording notices |
| **Free-tier abuse** | Every free hour costs real money ($0.04 an hour on hosted turbo) | Small free allowance tied to a verified account; rate limits per account |

## 12. Sources

Every web page below was read between 2 and 11 December 2026. Pages that blocked automated reading are noted where cited. Myna's own throughput figure is a design target from its design document (SPEC.md), not a measurement.

### Competitors and products

- **apps.apple.com**: [Turbo AI](https://apps.apple.com/us/app/6502794561) · [StudyFetch](https://apps.apple.com/us/app/studyfetch-make-learning-easy/id6663574866) · [Mindgrasp](https://apps.apple.com/us/app/mindgrasp/id1638182014)
- **ava.me**: [Ava](https://ava.me/pricing)
- **bluedothq.com**: [Bluedot](https://www.bluedothq.com/pricing)
- **chidiwilliams.github.io**: [Buzz FAQ](https://chidiwilliams.github.io/buzz/docs/faq)
- **coconote.app**: [Coconote](https://coconote.app/upgrade)
- **descript.com**: [Descript](https://www.descript.com/pricing)
- **docs.granola.ai**: [Granola languages](https://docs.granola.ai/help-center/customising-granola/multi-language)
- **education.apple.com**: [Apple Education Community](https://education.apple.com/story/250015342)
- **fireflies.ai**: [$1B valuation, Jun 2025](https://fireflies.ai/blog/fireflies-1-billion-valuation/)
- **genio.co**: [Genio](https://genio.co/pricing/individuals) · [renamed Jun 2025](https://genio.co/blog/rebranding-genio-journey-unlock-better-learning) · [Free via UK DSA](https://genio.co/pricing/get-genio-free)
- **goodnotes.com**: [Goodnotes](https://goodnotes.com/pricing) · [on-device or cloud](https://www.goodnotes.com/blog/record-and-transcribe-meetings-on-ipad)
- **granola.ai**: [Granola](https://www.granola.ai/pricing) · [Free for 12 months](https://www.granola.ai/students) · [Security and privacy](https://www.granola.ai/security)
- **guide.fireflies.ai**: [Billing terms](https://guide.fireflies.ai/articles/9606045468-fireflies-billing-terms) · [Pro features](https://guide.fireflies.ai/articles/1092250300-learn-about-fireflies-pro-tier-features)
- **happyscribe.com**: [Happy Scribe pricing](https://www.happyscribe.com/pricing)
- **help.descript.com**: [EDU plan](https://help.descript.com/billing-payments-plans/nfp-edu)
- **help.knowt.com**: [Knowt free plan](https://help.knowt.com/en/articles/16905163-what-s-included-in-the-free-plan-for-students)
- **jamworks.com**: [Jamworks](https://www.jamworks.com/pricing) · [Sold through DSA](https://www.jamworks.com/news/jamworks-notes-50-dsa-price-reduction)
- **knowt.com**: [Knowt](https://knowt.com/plans)
- **meetwave.io**: [MeetWave](https://meetwave.io/pricing)
- **morgen.so**: [Morgen](https://www.morgen.so/blog-posts/how-to-transcribe-google-meet)
- **notability.com**: [Notability](https://notability.com/pricing)
- **notta.ai**: [Notta](https://www.notta.ai/en/pricing) · [50% off yearly](https://www.notta.ai/education-plan)
- **otter.ai**: [Otter pricing](https://otter.ai/pricing) · [$100M ARR, Mar 2025](https://otter.ai/blog/otter-ai-breaks-100m-arr-barrier-and-transforms-business-meetings-launching-industry-first-ai-meeting-agent-suite) · [New languages, Nov 2026](https://otter.ai/blog/otter-ai-announces-its-biggest-multilingual-leap-yet-27-new-languages-and-multilingual-capabilities)
- **panopto.com**: [Panopto](https://www.panopto.com/pricing/)
- **recordmeeting.com**: [RecordMeeting](https://recordmeeting.com/pricing)
- **rev.com**: [Rev](https://www.rev.com/pricing)
- **scribbl.co**: [Scribbl](https://scribbl.co/pricing)
- **sonix.ai**: [Sonix](https://sonix.ai/pricing) · [20% off for life](https://sonix.ai/discounts) · [Trint pricing summary](https://sonix.ai/resources/trint-pricing.md)
- **support.echo360.com**: [Echo360](https://support.echo360.com/hc/en-us/articles/360035406171-Automatic-Speech-Recognition-ASR-Service-for-Media-Transcription)
- **support.google.com**: [Google Meet transcripts](https://support.google.com/meet/answer/12849897) · [Pixel Recorder](https://support.google.com/pixelphone/answer/16267698)
- **support.microsoft.com**: [Word Transcribe](https://support.microsoft.com/en-us/office/transcribe-your-recordings-7fc2efec-245e-45f0-b053-2a97531ecf57)
- **tactiq.io**: [Tactiq](https://tactiq.io/pricing)
- **toolradar.com**: [Toolradar](https://toolradar.com/tools/mindgrasp/pricing)
- **transcribe-audio.com**: [TranscribeAudio](https://transcribe-audio.com/pricing)
- **trint.com**: [Trint notice, Feb 2024](https://trint.com/de/p/landing/changes-to-trint-packaging-february-2024-usd)
- **turboscribe.ai**: [TurboScribe pricing](https://turboscribe.ai/pricing) · [TurboScribe home page](https://turboscribe.ai/)
- **verbit.ai**: [Verbit](https://verbit.ai/edu-subscription/)
- **vexascribe.com**: [VexaScribe](https://vexascribe.com/pricing) · ["Hosted OpenAI Whisper Large-v3"](https://vexascribe.com/)
- **zoom.us**: [Zoom pricing](https://zoom.us/pricing)

### Platforms (Google, Microsoft, Zoom, Apple)

- **blog.google**: [Google AI student offers](https://blog.google/innovation-and-ai/products/gemini-app/student-offer-google-ai/)
- **developer.apple.com**: [WWDC25](https://developer.apple.com/videos/play/wwdc2025/277/)
- **developers.google.com**: [Meet release notes](https://developers.google.com/workspace/meet/release-notes?hl=en)
- **knowledge.workspace.google.com**: [AI Pro for Education add-on](https://knowledge.workspace.google.com/admin/generative-ai/workspace-with-gemini/ai-pro-for-education)
- **learn.microsoft.com**: [Microsoft Learn](https://learn.microsoft.com/microsoftteams/copilot-ai-agents-overview) · [Microsoft Teams](https://learn.microsoft.com/microsoftteams/manage-meeting-recording-options) · [paid add-on](https://learn.microsoft.com/en-us/microsoft-365/education/guide/1-addons/addons-copilot)
- **support.apple.com**: [iPhone record and transcribe](https://support.apple.com/guide/iphone/record-and-transcribe-audio-iphbe11247b5/ios) · [Apple Notes and Voice Memos](https://support.apple.com/en-jo/guide/iphone/iphbe11247b5/ios)
- **workspaceupdates.googleblog.com**: [Workspace Updates](https://workspaceupdates.googleblog.com/2026/08/take-notes-with-me-for-in-person-meetings-is-now-available.html) · [Gemini "Take notes for me"](https://workspaceupdates.googleblog.com/2026/07/new-google-meet-take-notes-for-me-settings-for-admins-and-end-users.html)
- **zoom.com**: [AI Companion blog](https://www.zoom.com/en/blog/what-is-an-ai-companion-for-work/) · [Zoom Workplace Pro](https://www.zoom.com/en/products/collaboration-tools/zoom-workplace-pro/)

### Customer evidence and reviews

- **batod.org.uk**: [BATOD, BAEA and NDCS](https://www.batod.org.uk/about-us/batod-baea-ndcs-dsa-assistive-software-consultation/)
- **bdadyslexia.org.uk**: [British Dyslexia Association](https://www.bdadyslexia.org.uk/news/our-response-to-the-disabled-students-allowance-consultation-on-assistive-techonology)
- **ca.trustpilot.com**: [Notta reviews, p. 5](https://ca.trustpilot.com/review/notta.ai?page=5)
- **devforum.zoom.us**: [Zoom forum](https://devforum.zoom.us/t/zoom-cloud-recording-transcription-behavior-with-hindi-code-switched-audio/141709)
- **edaud.org**: [Millett, York University](https://www.edaud.org/assets/docs/1-article-21.pdf)
- **freedom.press**: [Freedom of the Press Foundation](https://freedom.press/digisec/blog/how-secure-are-journalists-favorite-transcription-tools/)
- **github.com**: [faster-whisper issue #279](https://github.com/SYSTRAN/faster-whisper/issues/279)
- **insidehighered.com**: [Inside Higher Ed](https://www.insidehighered.com/node/154231)
- **trustpilot.com**: [Otter 2-star reviews](https://www.trustpilot.com/review/otter.ai?stars=2) · [Notta 1-star reviews](https://www.trustpilot.com/review/notta.ai?stars=1) · [TurboScribe reviews, p. 10](https://www.trustpilot.com/review/turboscribe.ai?page=10) · [TurboScribe 1-star reviews](https://www.trustpilot.com/review/turboscribe.ai?stars=1) · [TurboScribe reviews, p. 2](https://www.trustpilot.com/review/turboscribe.ai?page=2) · [Glean (now Genio) reviews](https://www.trustpilot.com/review/glean.co) · [Otter 1-star reviews, p. 3](https://www.trustpilot.com/review/otter.ai?stars=1&page=3)
- **uk.trustpilot.com**: [Transkriptor reviews, p. 9](https://uk.trustpilot.com/review/transkriptor.com?page=9)
- **wonkhe.com**: [BATA via Wonkhe](https://wonkhe.com/blogs/cutting-disabled-students-allowance-software-risks-a-postcode-lottery-for-students)

### Universities and recording policy

- **auckland.ac.nz**: [Auckland](https://www.auckland.ac.nz/en/research/research-resources/research-data/collect-analyse-research-data/transcription.html)
- **canterbury.ac.nz**: [University of Canterbury](https://www.canterbury.ac.nz/study/study-support-info/gen-ai-at-uc/gen-ai-tools-at-uc/ai-recording-and-transcription-tools)
- **carleton.edu**: [Carleton College ITS](https://www.carleton.edu/ai/blog/an-uninvited-guest-what-you-should-know-about-otter-ais-notetaker/)
- **dundee.ac.uk**: [Dundee](https://www.dundee.ac.uk/corporate-information/policy-and-guidelines-recording-lectures)
- **gla.ac.uk**: [Glasgow](https://www.gla.ac.uk/myglasgow/policy/recording-teaching/guide/)
- **kb.wisc.edu**: [UW-Madison](https://kb.wisc.edu/helpdesk/news.php?id=13451)
- **news.vt.edu**: [Virginia Tech](https://news.vt.edu/notices/it/2026/03/it-ai-meeting-assistants.html)
- **policies.syr.edu**: [Syracuse](https://policies.syr.edu/policies/academic-rules-student-responsibilities-and-services/classroom-recording-policy/)
- **smu.edu**: [SMU](https://www.smu.edu/policy/2-academic-affairs/2-27-audio-video-recording-in-academic-settings)
- **teaching.temple.edu**: [Temple](https://teaching.temple.edu/sites/teaching/files/media/document/Temple%20AI%20Notetaker%20Guidelines.pdf)

### Students and market data

- **aca-secretariat.be**: [ACA summary](https://aca-secretariat.be/newsletter/hesa-publishes-first-release-of-2024-25-uk-student-data/)
- **arxiv.org**: [Contractor and Reyes, 2025](https://arxiv.org/html/2508.00717v1)
- **digitaleducationcouncil.com**: [DEC](https://www.digitaleducationcouncil.com/post/how-students-use-ai-the-evolving-relationship-between-ai-and-higher-education)
- **ec.europa.eu**: [Eurostat](https://ec.europa.eu/eurostat/statistics-explained/index.php?title=Tertiary_education_statistics)
- **giiresearch.com**: [GII](https://www.giiresearch.com/report/grvi2017893-ai-meeting-assistant-market-size-share-trends.html)
- **grandviewresearch.com**: [Grand View Research](https://www.grandviewresearch.com/industry-analysis/speech-to-text-api-market-report)
- **hepi.ac.uk**: [HEPI survey 2026](https://www.hepi.ac.uk/2026/03/12/new-hepi-and-kortext-report-student-generative-artificial-intelligence-survey-2026/) · [HEPI survey 2025](https://www.hepi.ac.uk/2025/02/26/student-generative-ai-survey-2025/)
- **iesalc.unesco.org**: [IESALC](https://www.iesalc.unesco.org/en/articles/shaping-future-higher-education-launch-unescos-global-trends-report)
- **iie.org**: [IIE Open Doors](https://www.iie.org/news/u-s-colleges-and-universities-host-1-1m-international-students-in-2025-2026-school-year/)
- **market.us**: [Market.us](https://market.us/report/ai-transcription-market/)
- **marketresearchfuture.com**: [Speech recognition](https://www.marketresearchfuture.com/reports/speech-recognition-market-1815) · [AI meeting assistants](https://www.marketresearchfuture.com/reports/ai-meeting-assistants-market-12218)
- **marketsandmarkets.com**: [MarketsandMarkets](https://www.marketsandmarkets.com/PressReleases/speech-voice-recognition.asp)
- **mordorintelligence.com**: [Mordor Intelligence](https://www.mordorintelligence.com/industry-reports/lecture-capture-systems-market)
- **nces.ed.gov**: [NCES Digest table 311.15](https://nces.ed.gov/programs/digest/d25/tables/dt25_311.15.asp) · [NCES disability fast fact](https://nces.ed.gov/fastfacts/display.asp?id=60)
- **news.careers360.com**: [Careers360](https://news.careers360.com/union-ministry-of-education-aishe-2022-23-24-report-higher-education-ger-heis-enrolment-female-ger-stem-students-enrolments)
- **researchandmarkets.com**: [Research and Markets](https://www.researchandmarkets.com/r/qwc0sa)
- **unesco.org**: [UNESCO](https://www.unesco.org/en/articles/number-students-higher-education-more-doubled-20-years-inequalities-remain)

### Law, regulation and funding

- **accessible-eu-centre.ec.europa.eu**: [AccessibleEU](https://accessible-eu-centre.ec.europa.eu/content-corner/news/eaa-comes-effect-june-2025-are-you-ready-2025-01-31_en)
- **bairdholm.com**: [Baird Holm](https://www.bairdholm.com/blog/core-privacy-claims-against-ai-note-taking-platform-survive-dismissal/)
- **blog.superhuman.com**: [Superhuman](https://blog.superhuman.com/superhuman-acquires-fathom/)
- **consult.education.gov.uk**: [DfE consultation document (PDF)](https://consult.education.gov.uk/disabled-students-allowance-team/assistive-software-funded-through-disabled-student/supporting_documents/assistive_software_funded_through_dsa_consultation_march_2026pdf)
- **dataprivacyandsecurityinsider.com**: [Data Privacy + Security Insider](https://www.dataprivacyandsecurityinsider.com/2025/12/lawsuit-alleges-fireflies-ai-corp-illegally-collects-biometric-data-from-virtual-meetings/)
- **edpb.europa.eu**: [EDPB Guidelines 02/2021](https://www.edpb.europa.eu/system/files/2021-07/edpb_guidelines_202102_on_vva_v2.0_adopted_en.pdf)
- **gov.uk**: [DfE DSA consultation page](https://www.gov.uk/government/consultations/assistive-software-funded-through-disabled-students-allowance)
- **govinfo.gov**: [Federal Register](https://www.govinfo.gov/content/pkg/FR-2026-04-20/html/2026-07663.htm)
- **kpbs.org**: [KPBS/NPR](https://www.kpbs.org/news/science-technology/2025/08/15/class-action-suit-claims-otter-ai-secretly-records-private-work-conversations)
- **rcfp.org**: [RCFP](https://www.rcfp.org/introduction-to-reporters-recording-guide/)
- **siliconangle.com**: [SiliconANGLE](https://siliconangle.com/2026/10/20/otter-ai-raises-320m-in-funding-for-its-ai-meeting-assistant/)
- **storage.courtlistener.com**: [Otter dismissal order, 13 Aug 2026](https://storage.courtlistener.com/recap/gov.uscourts.cand.454675/gov.uscourts.cand.454675.68.0.pdf)
- **techcrunch.com**: [Turbo AI, Oct 2025](https://techcrunch.com/2025/10/23/20-year-old-dropouts-built-ai-notetaker-turbo-ai-to-5-million-users) · [Granola Series C, Mar 2026](https://techcrunch.com/2026/03/25/granola-raises-125m-hits-1-5b-valuation-as-it-expands-from-meeting-notetaker-to-enterprise-ai-app/) · [Otter $320M financing, Oct 2026](https://techcrunch.com/?p=3179152)

### Technology and infrastructure

- **console.groq.com**: [Whisper large-v3-turbo](https://console.groq.com/docs/model/whisper-large-v3-turbo) · [Whisper large-v3](https://console.groq.com/docs/model/whisper-large-v3)
- **developers.cloudflare.com**: [Cloudflare R2](https://developers.cloudflare.com/r2/pricing/)
- **github.com**: [Vexa](https://github.com/Vexa-ai/vexa) · [Attendee](https://github.com/attendee-labs/attendee)
- **hetzner.com**: [Hetzner GPU servers](https://www.hetzner.com/dedicated-rootserver/matrix-gpu/) · [Hetzner Cloud](https://www.hetzner.com/cloud/cost-optimized/)
- **huggingface.co**: [Open ASR Leaderboard](https://huggingface.co/spaces/hf-audio/open_asr_leaderboard) · [Transformers.js WebGPU guide](https://huggingface.co/docs/transformers.js/guides/webgpu) · [whisper-large-v3-turbo model card](https://huggingface.co/openai/whisper-large-v3-turbo) · [distil-large-v3 model card](https://huggingface.co/distil-whisper/distil-large-v3)
- **meetingbaas.com**: [Meeting BaaS](https://www.meetingbaas.com/en/pricing)
- **paddle.com**: [Paddle](https://www.paddle.com/pricing)
- **recall.ai**: [Recall.ai](https://www.recall.ai/pricing)

### Innovation framework

- **deloitte.com**: [Deloitte (Doblin)](https://www.deloitte.com/us/en/services/consulting/services/gx-innovation-doblin-consulting-services.html)
- **deloittedigital.com**: [Ten Types of Innovation (Doblin)](https://www.deloittedigital.com/us/en/capabilities/creative-experience-design/applied-design-innovation/ten-types.html) · [Ten Types of Innovation (Doblin, current URL)](https://www.deloittedigital.com/us/en/accelerators/ten-types.html)
- **mindtools.com**: [Mindtools](https://www.mindtools.com/as67pbm/doblins-10-types-of-innovation/)
- **toolshero.com**: [Toolshero](https://www.toolshero.com/innovation/doblins-10-types-of-innovation/)
- **wiley.com**: [Keeley et al., *Ten Types of Innovation*, Wiley 2013](https://www.wiley.com/en-us/shop/general-introductory-business-management/ten-types-of-innovation-the-discipline-of-building-breakthroughs-p-9781118504246)
