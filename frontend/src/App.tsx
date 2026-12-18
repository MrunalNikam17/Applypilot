import { useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  type Application,
  type ApplicationStatus,
  type DashboardData,
  type JobDetail,
  type JobSummary,
  type MatchStatus,
  type Profile,
  type SkillGap,
  type SkillTaxonomy,
} from "./api";
import { MatchBadge } from "./components/MatchBadge";

type Page = "search" | "dashboard" | "profile" | "tracker";
const statuses: ApplicationStatus[] = ["saved", "applied", "interview", "rejected"];

function Skeletons() {
  return <div className="skeleton-list" aria-label="Loading jobs">
    {[0, 1, 2].map((item) => <div className="skeleton-card" key={item} />)}
  </div>;
}

function ErrorMessage({ message, retry }: { message: string; retry?: () => void }) {
  return <div className="notice error" role="alert">
    <strong>Something went wrong</strong><span>{message}</span>
    {retry && <button className="button secondary" onClick={retry}>Try again</button>}
  </div>;
}

function EligibilityChips({ eligibility }: { eligibility: JobSummary["eligibility"] }) {
  const workStyle = eligibility.remote_type === "remote_check_eligibility"
    ? "Remote (check eligibility)"
    : eligibility.remote_type === "us_only"
      ? "US only"
      : eligibility.remote_type;
  const fields: Array<[string, string | number | null]> = [
    ["Location", eligibility.location_bucket],
    ["Work style", workStyle],
    ["Level fit", eligibility.level_fit],
  ];
  return <div className="chips">{fields.filter(([, value]) => value !== null).map(([name, value]) =>
    <span className="chip" key={name}>{name}: {String(value).replaceAll("_", " ")}</span>)}</div>;
}

function App() {
  const [page, setPage] = useState<Page>("search");
  const [jobs, setJobs] = useState<JobSummary[]>([]);
  const [query, setQuery] = useState("");
  const [location, setLocation] = useState("");
  const [remote, setRemote] = useState("");
  const [seniority, setSeniority] = useState("");
  const [sort, setSort] = useState<"match" | "recent">("match");
  const [showSeniorRoles, setShowSeniorRoles] = useState(false);
  const [domainFilter, setDomainFilter] = useState(true);
  const [offset, setOffset] = useState(0);
  const [total, setTotal] = useState(0);
  const [loadingJobs, setLoadingJobs] = useState(true);
  const [jobError, setJobError] = useState("");
  const [selected, setSelected] = useState<JobDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState("");
  const [failedDetailId, setFailedDetailId] = useState<number | null>(null);
  const [dashboard, setDashboard] = useState<DashboardData | null>(null);
  const [gaps, setGaps] = useState<SkillGap[]>([]);
  const [profile, setProfile] = useState<Profile | null>(null);
  const [taxonomy, setTaxonomy] = useState<SkillTaxonomy | null>(null);
  const [profileError, setProfileError] = useState("");
  const [applications, setApplications] = useState<Application[]>([]);
  const [trackerFilter, setTrackerFilter] = useState("");
  const [pageError, setPageError] = useState("");
  const [pageRefresh, setPageRefresh] = useState(0);
  const [notice, setNotice] = useState("");
  const [matchStatus, setMatchStatus] = useState<MatchStatus>({
    state: "idle",
    processed: 0,
    total: 0,
    started_at: null,
  });
  const [matchStatusError, setMatchStatusError] = useState("");
  const previousMatchState = useRef<MatchStatus["state"]>("idle");

  const loadJobs = useCallback(async () => {
    setLoadingJobs(true);
    setJobError("");
    try {
      const params = new URLSearchParams({
        domain_filter: String(domainFilter),
        sort,
        show_senior_roles: String(showSeniorRoles),
        limit: "20",
        offset: String(offset),
      });
      if (query.trim()) params.set("q", query.trim());
      if (location) params.set("location_bucket", location);
      if (remote) params.set("remote_type", remote);
      if (seniority) params.set("seniority", seniority);
      const result = await api<{ items: JobSummary[]; total: number }>(`/jobs?${params}`);
      setJobs(result.items);
      setTotal(result.total);
    } catch (error) {
      setJobError(error instanceof Error ? error.message : "Could not load jobs.");
    } finally {
      setLoadingJobs(false);
    }
  }, [domainFilter, location, offset, query, remote, seniority, showSeniorRoles, sort]);

  useEffect(() => { void loadJobs(); }, [loadJobs]);

  const pollMatchStatus = useCallback(async () => {
    try {
      setMatchStatus(await api<MatchStatus>("/matches/status"));
      setMatchStatusError("");
    } catch {
      setMatchStatusError("Unable to check match updates right now.");
    }
  }, []);

  useEffect(() => {
    void pollMatchStatus();
    const timer = window.setInterval(() => void pollMatchStatus(), 1500);
    return () => window.clearInterval(timer);
  }, [pollMatchStatus]);

  const openJob = useCallback(async (id: number) => {
    setSelected(null);
    setDetailError("");
    setDetailLoading(true);
    setPage("search");
    try {
      setSelected(await api<JobDetail>(`/jobs/${id}`));
      setFailedDetailId(null);
    } catch (error) {
      setFailedDetailId(id);
      setDetailError(error instanceof Error ? error.message : "Could not load job detail.");
    } finally {
      setDetailLoading(false);
    }
  }, []);

  useEffect(() => {
    if (previousMatchState.current === "running" && matchStatus.state === "done") {
      void loadJobs();
      if (selected !== null) {
        void openJob(selected.job_id);
      }
    }
    previousMatchState.current = matchStatus.state;
  }, [loadJobs, matchStatus.state, openJob, selected]);

  useEffect(() => {
    setPageError("");
    if (page === "dashboard") {
      Promise.all([
        api<DashboardData>("/dashboard"),
        api<{ items: SkillGap[] }>("/dashboard/skill-gaps?limit=8"),
      ]).then(([data, skillGaps]) => {
        setDashboard(data);
        setGaps(skillGaps.items);
      }).catch((error: unknown) => setPageError(error instanceof Error ? error.message : "Could not load dashboard."));
    } else if (page === "profile") {
      setProfileError("");
      api<Profile>("/profile").then(setProfile)
        .catch((error: unknown) => setProfileError(error instanceof Error ? error.message : "Could not load profile."));
      if (taxonomy === null) {
        api<SkillTaxonomy>("/profile/taxonomy").then(setTaxonomy).catch(() => undefined);
      }
    } else if (page === "tracker") {
      const filter = trackerFilter ? `?status=${trackerFilter}` : "";
      api<{ items: Application[] }>(`/applications${filter}`).then((result) => setApplications(result.items))
        .catch((error: unknown) => setPageError(error instanceof Error ? error.message : "Could not load applications."));
    }
  }, [matchStatus.state, page, pageRefresh, trackerFilter]);

  const retryMatchRecompute = async () => {
    try {
      setMatchStatus(await api<MatchStatus>("/matches/recompute", { method: "POST" }));
      setMatchStatusError("");
    } catch (error) {
      setMatchStatusError(error instanceof Error ? error.message : "Unable to update matches. Please try again.");
    }
  };

  const saveApplication = async (jobId: number) => {
    try {
      await api<Application>("/applications", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ job_id: jobId, status: "saved" }),
      });
      setNotice("Job saved to your tracker.");
    } catch (error) {
      setNotice(error instanceof Error ? error.message : "Could not save this job.");
    }
  };

  const updateApplication = async (id: number, patch: Partial<Pick<Application, "status" | "notes">>) => {
    try {
      const updated = await api<Application>(`/applications/${id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(patch),
      });
      setApplications((items) => items.map((item) => item.id === id ? updated : item));
    } catch (error) {
      setPageError(error instanceof Error ? error.message : "Could not update application.");
    }
  };

  const loadProfile = async () => {
    try {
      setProfileError("");
      setProfile(await api<Profile>("/profile"));
    } catch (error) {
      setProfileError(error instanceof Error ? error.message : "Could not load profile.");
    }
  };

  const normalizeSkillName = (raw: string): { canonical: string; isCustom: boolean } => {
    const trimmed = raw.trim();
    if (!trimmed || !taxonomy) return { canonical: trimmed, isCustom: false };
    const cleaned = trimmed.toLowerCase().replace(/[\s_-]+/g, " ");
    const mapped = taxonomy.aliases[cleaned] ?? taxonomy.aliases[trimmed];
    if (mapped) return { canonical: mapped, isCustom: false };
    if (taxonomy.skills.includes(trimmed)) return { canonical: trimmed, isCustom: false };
    return { canonical: trimmed, isCustom: true };
  };

  const updateSkill = (index: number, key: "canonical" | "evidence_refs", value: string) => {
    if (!profile) return;
    const skills = [...profile.skills];
    if (key === "canonical") {
      const normalized = normalizeSkillName(value);
      skills[index] = {
        ...skills[index],
        canonical: value,
        is_custom: value.trim() ? normalized.isCustom : false,
      };
    } else {
      skills[index] = {
        ...skills[index],
        evidence_refs: value.trim() ? [value] : [],
      };
    }
    setProfile({ ...profile, skills });
  };

  const normalizeSkillAt = (index: number) => {
    if (!profile) return;
    const current = profile.skills[index];
    if (!current) return;
    const { canonical, isCustom } = normalizeSkillName(current.canonical);
    if (!canonical) return;
    const skills = [...profile.skills];
    skills[index] = {
      ...current,
      canonical,
      source_terms: canonical !== current.canonical.trim() && !current.source_terms.includes(current.canonical.trim())
        ? [...current.source_terms, current.canonical.trim()]
        : current.source_terms,
      is_custom: isCustom,
    };
    setProfile({ ...profile, skills });
  };

  const saveProfile = async () => {
    if (!profile) return;
    try {
      const saved = await api<Profile>("/profile", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(profile),
      });
      setProfile(saved);
      setNotice("Profile updated. Updating your matches...");
      void pollMatchStatus();
    } catch (error) {
      setProfileError(error instanceof Error ? error.message : "Could not save profile.");
    }
  };

  const uploadResume = async (file?: File) => {
    if (!file) return;
    try {
      setProfileError("");
      const parsed = await api<Profile>("/profile/resume", {
        method: "POST",
        headers: { "Content-Type": "application/pdf" },
        body: file,
      });
      setProfile(parsed);
      setNotice("Resume parsed and saved. Updating your matches...");
      void pollMatchStatus();
    } catch (error) {
      setProfileError(error instanceof Error ? error.message : "Could not parse resume.");
    }
  };

  const loadSampleProfile = async () => {
    try {
      setProfileError("");
      const sample = await api<Profile>("/profile/sample", { method: "POST" });
      setProfile(sample);
      setNotice("Sample profile loaded. Updating your matches...");
      void pollMatchStatus();
    } catch (error) {
      setProfileError(error instanceof Error ? error.message : "Could not load sample profile.");
    }
  };

  const resetProfile = async () => {
    try {
      setProfileError("");
      const cleared = await api<Profile>("/profile/reset", { method: "POST" });
      setProfile(cleared);
      setNotice("Profile reset.");
      void pollMatchStatus();
      void loadJobs();
    } catch (error) {
      setProfileError(error instanceof Error ? error.message : "Could not reset profile.");
    }
  };

  const isEmptyProfile = Boolean(
    profile && profile.skills.length === 0 && profile.experience.length === 0 && profile.projects.length === 0
  );

  return <div className="app-shell">
    <header className="topbar">
      <a className="brand" href="#" onClick={(event) => { event.preventDefault(); setPage("search"); setSelected(null); }}>
        <span className="brand-mark">A</span><span>ApplyPilot<small>Career search, made clearer</small></span>
      </a>
      <nav aria-label="Main navigation">
        {(["search", "dashboard", "profile", "tracker"] as Page[]).map((item) =>
          <button key={item} className={`nav-link ${page === item ? "active" : ""}`} onClick={() => { setPage(item); setSelected(null); }}>
            {item === "search" ? "Find jobs" : item[0].toUpperCase() + item.slice(1)}
          </button>)}
      </nav>
      <span className="avatar">M</span>
    </header>

    {matchStatus.state === "running" && <div className="match-progress" role="status">
      <strong>Updating your matches...</strong>
      <span>{matchStatus.processed.toLocaleString()} / {matchStatus.total.toLocaleString()}</span>
    </div>}
    {(matchStatus.state === "failed" || matchStatusError) && <div className="match-progress failed" role="alert">
      <span>{matchStatusError || "Match updates did not finish."}</span>
      <button className="button secondary" onClick={() => void retryMatchRecompute()}>Retry</button>
    </div>}

    {notice && <div className="toast" role="status"><span>{notice}</span><button aria-label="Dismiss" onClick={() => setNotice("")}>×</button></div>}

    <main>
      {page === "search" && <>
        <section className="hero">
          <div className="eyebrow">YOUR NEXT STEP STARTS HERE</div>
          <h1>Find a role that fits <em>you.</em></h1>
          <p>Explore opportunities with skill matches grounded in your profile — not guesswork.</p>
        </section>
        <section className="search-panel" aria-label="Job search">
          <label className="search-field"><span aria-hidden="true">⌕</span>
            <input aria-label="Search roles" value={query} onChange={(event) => { setQuery(event.target.value); setOffset(0); }} placeholder="Role, company, or keyword" />
          </label>
          <select aria-label="Location" value={location} onChange={(event) => { setLocation(event.target.value); setOffset(0); }}>
            <option value="">All locations</option><option value="india">India</option><option value="remote">Remote</option><option value="outside_india_onsite">Outside India</option>
          </select>
          <select aria-label="Work style" value={remote} onChange={(event) => { setRemote(event.target.value); setOffset(0); }}>
            <option value="">Any work style</option><option value="remote">Remote</option><option value="hybrid">Hybrid</option><option value="onsite">On-site</option>
          </select>
          <select aria-label="Seniority" value={seniority} onChange={(event) => { setSeniority(event.target.value); setOffset(0); }}>
            <option value="">Any level</option><option value="intern">Intern</option><option value="new_grad">New grad</option><option value="junior">Junior</option><option value="mid">Mid</option><option value="senior">Senior</option>
          </select>
          <select aria-label="Sort jobs" value={sort} onChange={(event) => setSort(event.target.value as "match" | "recent")}>
            <option value="match">Skill match</option><option value="recent">Most recent</option>
          </select>
          <label className="domain-toggle"><input type="checkbox" checked={domainFilter} onChange={(event) => setDomainFilter(event.target.checked)} /> Target domains</label>
          <label className="domain-toggle"><input type="checkbox" checked={showSeniorRoles} onChange={(event) => { setShowSeniorRoles(event.target.checked); setOffset(0); }} /> Show senior roles</label>
        </section>
        <div className="results-heading"><div><h2>{selected ? "Job details" : "Recommended roles"}</h2><p>{selected ? "Review the match details and original posting." : `${total.toLocaleString()} roles based on your profile`}</p></div>
          {selected && <button className="button secondary" onClick={() => setSelected(null)}>← Back to results</button>}
        </div>
        {detailLoading && <div className="detail-card"><div className="skeleton-card" /></div>}
        {detailError && <ErrorMessage message={detailError} retry={() => {
          if (failedDetailId !== null) void openJob(failedDetailId);
        }} />}
        {selected ? <JobDetailView detail={selected} onSave={() => void saveApplication(selected.job_id)} /> :
          loadingJobs && jobs.length === 0 ? <Skeletons /> : jobError ? <ErrorMessage message={jobError} retry={() => void loadJobs()} /> : jobs.length === 0 ?
            <div className="empty-state"><div className="empty-icon">⌕</div><h3>No roles found</h3><p>Try changing your search or filters to see more opportunities.</p><button className="button secondary" onClick={() => { setQuery(""); setLocation(""); setRemote(""); setSeniority(""); }}>Clear filters</button></div> :
            <div className="job-layout"><div className="job-list">{jobs.map((job) =>
              <article className={`job-card ${job.is_stale ? "stale" : ""}`} key={job.job_id} aria-busy={matchStatus.state === "running"} onClick={() => void openJob(job.job_id)} tabIndex={0} onKeyDown={(event) => { if (event.key === "Enter") void openJob(job.job_id); }}>
                <div className="company-avatar">{job.company.slice(0, 1).toUpperCase()}</div>
                <div className="job-card-main"><div className="job-title-row"><h3>{job.title}</h3><MatchBadge band={job.match_band} percentage={job.match_pct} reason={job.reason} /></div>
                  <p className="company-line">{job.company} <span>·</span> {job.location || "Location not listed"}</p>
                  <EligibilityChips eligibility={job.eligibility} />
                  <div className="job-footer"><span className="required-count">{job.required_skills_matched} of {job.required_skills_total} required skills</span>
                    {job.bonus_skills_matched.length > 0 && <span className="bonus-line">ⓘ Bonus skills matched: {job.bonus_skills_matched.join(", ")}</span>}
                  </div>
                </div>
              </article>)}
              <div className="pagination"><span>Showing {offset + 1}–{Math.min(offset + jobs.length, total)} of {total}</span><div>
                <button className="button secondary" disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 20))}>Previous</button>
                <button className="button secondary" disabled={offset + 20 >= total} onClick={() => setOffset(offset + 20)}>Next</button>
              </div></div>
              </div>
            </div>}
      </>}

      {page === "dashboard" && <section className="page-section">
        <div className="page-title"><div className="eyebrow">YOUR MOMENTUM</div><h1>Dashboard</h1><p>A snapshot of your matches and the skills employers ask for.</p></div>
        {pageError ? <ErrorMessage message={pageError} retry={() => setPageRefresh((value) => value + 1)} /> : !dashboard ? <Skeletons /> : <>
          {dashboard.is_stale && <p className="stale-note">Showing previous match results while your profile updates.</p>}
          <div className={`metric-grid ${dashboard.is_stale ? "stale" : ""}`}>
            <MetricCard label="Current matches" value={dashboard.total_matches} hint="Jobs scored for your profile" />
            <MetricCard label="Strong skill matches" value={dashboard.band_distribution.strong} hint="Required skills align closely" />
            <MetricCard label="Moderate matches" value={dashboard.band_distribution.moderate} hint="Some required skills align" />
            <MetricCard label="Not enough data" value={dashboard.band_distribution.insufficient_data} hint="No required skills extracted" />
          </div>
          <div className={`content-card ${dashboard.is_stale ? "stale" : ""}`}><h2>Most requested missing skills</h2><p className="muted">Ranked by demand across your top matches. Suggestions never ask you to claim a skill you don't have.</p>
            {gaps.length === 0 ? <EmptyLine text="No skill gaps to show yet." /> : <div className="gap-list">{gaps.map((gap) =>
              <div className="gap-row" key={gap.canonical}><div><strong>{gap.canonical}</strong><p>{gap.suggestion}</p></div><span className="demand-pill">Requested in {gap.demand} roles</span></div>)}</div>}
          </div>
        </>}
      </section>}

      {page === "profile" && <section className="page-section">
        <div className="page-title"><div className="eyebrow">YOUR EXPERIENCE</div><h1>Profile</h1><p>Keep your skills and notes up to date to improve your matches.</p></div>
        {profileError && <ErrorMessage message={profileError} retry={() => void loadProfile()} />}
        {!profile ? <div className="content-card"><Skeletons /></div> : <>
          {isEmptyProfile && <div className="content-card upload-card"><div><h2>Upload your resume (PDF) or add your skills</h2><p className="muted">Start from a PDF resume, add skills with autocomplete below, or try a sample profile.</p></div>
            <button className="button secondary" onClick={() => void loadSampleProfile()}>Load sample profile</button>
          </div>}
          <div className="content-card upload-card"><div><h2>Import your resume</h2><p className="muted">PDF only (max 5 MB). Parsed details are editable before you save.</p></div>
            <label className="button secondary upload-button">Upload PDF<input type="file" accept="application/pdf,.pdf" onChange={(event) => void uploadResume(event.target.files?.[0])} /></label>
          </div>
          <div className="content-card"><div className="section-heading"><div><h2>Skills ({profile.skills.length} / 100)</h2><p className="muted">Every skill in your profile counts equally toward matching. Optionally note where you used it.</p></div>
            <button className="button secondary" disabled={profile.skills.length >= 100} onClick={() => setProfile({ ...profile, skills: [...profile.skills, { canonical: "", source_terms: [], evidence_refs: [], is_custom: false }] })}>+ Add skill</button></div>
            {taxonomy && <datalist id="skills-taxonomy-options">{taxonomy.skills.map((name) => <option key={name} value={name} />)}</datalist>}
            {profile.skills.length >= 100 && <p className="muted">Maximum 100 skills per profile reached.</p>}
            {profile.skills.length === 0 ? <EmptyLine text="No skills yet. Upload your resume (PDF), add skills, or load the sample profile." /> : <div className="skill-editor">{profile.skills.map((skill, index) => {
              const isCustom = Boolean(skill.canonical.trim()) && (skill.is_custom || (taxonomy ? normalizeSkillName(skill.canonical).isCustom : false));
              return <div className="skill-edit-row" key={index}><label>Skill<input list="skills-taxonomy-options" value={skill.canonical} onChange={(event) => updateSkill(index, "canonical", event.target.value)} onBlur={() => normalizeSkillAt(index)} placeholder="e.g. Python" />{isCustom && <small className="custom-skill-note">Not in our skill list, so it won&apos;t match jobs.</small>}</label>
                <label>Where I used it (optional)<input value={skill.evidence_refs.join(", ")} onChange={(event) => updateSkill(index, "evidence_refs", event.target.value)} placeholder="e.g. YouTubeRAG project, internship" /></label>
                <button className="icon-button" aria-label={`Remove ${skill.canonical || "skill"}`} onClick={() => setProfile({ ...profile, skills: profile.skills.filter((_, itemIndex) => itemIndex !== index) })}>×</button>
              </div>;
            })}</div>}
          </div>
          <div className="content-card"><h2>Experience & projects</h2><div className="record-grid">
            {[...profile.experience.map((record) => ({ record, kind: "Experience" })), ...profile.projects.map((record) => ({ record, kind: "Project" }))].map(({ record, kind }, index) =>
              <div className="record-card" key={`${kind}-${String(record.id ?? index)}`}><span className="eyebrow">{kind}</span><strong>{String(record.role ?? record.name ?? "Untitled")}</strong><span>{String(record.company ?? record.description ?? "")}</span><code>{String(record.id ?? "No evidence ID")}</code></div>)}
            {!profile.experience.length && !profile.projects.length && <EmptyLine text="No experience or project records are listed." />}
          </div></div>
          <div className="form-actions">
            <button className="button secondary" onClick={() => void resetProfile()}>Reset my profile</button>
            <button className="button primary" onClick={() => void saveProfile()}>Save profile</button>
          </div>
        </>}
      </section>}

      {page === "tracker" && <section className="page-section">
        <div className="page-title"><div className="eyebrow">KEEP IT ORGANIZED</div><h1>Application tracker</h1><p>Save roles and keep notes on every application.</p></div>
        <div className="filter-toolbar"><span>{applications.length} tracked roles</span><select aria-label="Filter application status" value={trackerFilter} onChange={(event) => setTrackerFilter(event.target.value)}><option value="">All statuses</option>{statuses.map((status) => <option key={status} value={status}>{status}</option>)}</select></div>
        {pageError ? <ErrorMessage message={pageError} retry={() => setPageRefresh((value) => value + 1)} /> : applications.length === 0 ? <div className="empty-state"><div className="empty-icon">✓</div><h3>Your tracker is ready</h3><p>Save a job from its details to keep it here.</p><button className="button primary" onClick={() => setPage("search")}>Explore jobs</button></div> :
          <div className="tracker-list">{applications.map((item) =>
            <article className="tracker-card" key={item.id}><div className="tracker-heading"><div><h3>{item.title}</h3><p>{item.company}</p></div><a className="text-link" href={item.url} target="_blank" rel="noreferrer">Original posting ↗</a></div>
              <div className="tracker-controls"><label>Status<select value={item.status} onChange={(event) => void updateApplication(item.id, { status: event.target.value as ApplicationStatus })}>{statuses.map((status) => <option key={status} value={status}>{status}</option>)}</select></label>
                <label className="notes-field">Notes<textarea value={item.notes} onChange={(event) => setApplications((all) => all.map((app) => app.id === item.id ? { ...app, notes: event.target.value } : app))} onBlur={(event) => void updateApplication(item.id, { notes: event.target.value })} placeholder="Add a note or follow-up reminder..." /></label></div>
            </article>)}</div>}
      </section>}
    </main>
    <footer><span>ApplyPilot</span><span>Your profile is stored anonymously in this demo and deleted after 14 days of inactivity.</span></footer>
  </div>;
}

function JobDetailView({ detail, onSave }: { detail: JobDetail; onSave: () => void }) {
  const matched = detail.components.matched_skills ?? [];
  const missing = detail.components.missing_skills ?? [];
  return <article className={`detail-card ${detail.is_stale ? "stale" : ""}`}>
    {detail.is_stale && <p className="stale-note">Showing the previous match while your profile updates.</p>}
    <div className="detail-top"><div><div className="eyebrow">{detail.domain.replaceAll("_", " ")} ROLE</div><h2>{detail.title}</h2><p>{detail.company} · {detail.location || "Location not listed"}</p></div><MatchBadge band={detail.match_band} percentage={detail.match_pct} reason={detail.reason} /></div>
    <div className="detail-actions"><button className="button secondary" onClick={onSave}>＋ Save to tracker</button><a className="button primary" href={detail.url} target="_blank" rel="noreferrer">Apply at original posting ↗</a></div>
    <div className="eligibility-section"><h3>Eligibility</h3><EligibilityChips eligibility={detail.eligibility} /></div>
    <div className="explanation-box"><span className="eyebrow">WHY THIS MATCH</span><p>{detail.explanation || "No explanation is available for this role."}</p></div>
    <div className="detail-columns">
      <section><h3><span className="skill-icon matched">✓</span> Skills in your profile</h3>{matched.length ? matched.map((skill, index) =>
        <div className="skill-detail matched-skill" key={`${skill.canonical}-${index}`}><strong>{skill.canonical}</strong>{skill.evidence_refs?.length ? <span>Used in: {skill.evidence_refs.join(", ")}</span> : <span>In your profile</span>}</div>) : <EmptyLine text="No matched required skills were found." />}</section>
      <section><h3><span className="skill-icon missing">−</span> Skills to build</h3>{missing.length ? missing.map((skill, index) =>
        <div className="skill-detail missing-skill" key={`${skill.canonical}-${index}`}><strong>{skill.canonical}</strong><span>Not listed in your profile</span></div>) : <EmptyLine text="No missing required skills." />}</section>
    </div>
    <div className="bonus-detail"><p>ⓘ Bonus skills matched: {detail.bonus_skills_matched.length ? detail.bonus_skills_matched.join(", ") : "None"}</p></div>
    <section className="improve-section"><h3>Improve your match</h3><p className="muted">Build experience honestly — never claim a skill you haven't used.</p>
      {detail.improvement_suggestions.length === 0 ? <EmptyLine text="No skill suggestions available for this role." /> : detail.improvement_suggestions.slice(0, 3).map((item, index) =>
        <div className="suggestion-row" key={`${item.skill ?? item.canonical}-${index}`}><span>{index + 1}</span><div><strong>{item.skill ?? item.canonical}</strong><p>{item.suggestion || "Look for a small project or learning task where you can practice this skill."}</p></div></div>)}
    </section>
    <section className="description-section"><h3>About the role</h3><p>{detail.description || "No description provided."}</p></section>
  </article>;
}

function MetricCard({ label, value, hint }: { label: string; value: number; hint: string }) {
  return <div className="metric-card"><span>{label}</span><strong>{value.toLocaleString()}</strong><small>{hint}</small></div>;
}

function EmptyLine({ text }: { text: string }) {
  return <p className="empty-line">{text}</p>;
}

export default App;
