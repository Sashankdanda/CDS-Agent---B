import React from 'react';
import {
  Activity, ArrowLeft, ArrowRight, Boxes, Braces, CheckCircle2,
  Database, FileSearch, GitBranch, Layers3, Search, ShieldCheck, Sparkles,
  Workflow, Zap, type LucideIcon,
} from 'lucide-react';

interface AboutProjectProps { onBack: () => void; }

const landscape = [
  { title: 'Source data', icon: Database, rows: ['SAP CDS views', 'CDS fields', 'CDS source code'] },
  { title: 'Backend processing', icon: Braces, rows: ['Python · FastAPI', 'Metadata analysis', 'Dependency analysis'] },
  { title: 'AI / intelligence', icon: Sparkles, rows: ['LLM integration', 'Requirement understanding', 'Semantic analysis'] },
  { title: 'SAP integration', icon: Zap, rows: ['SAP ADT APIs', 'SAP repository', 'Activation verification'] },
  { title: 'Delivery', icon: Layers3, rows: ['React web application', 'Mapping results', 'Wrapper status'] },
];

const challenges: Array<{ title: string; description: string; icon: LucideIcon }> = [
  { title: 'CDS discovery', description: 'Finding relevant views across large SAP repositories.', icon: Search },
  { title: 'Metadata complexity', description: 'Interpreting fields, associations, joins, and source dependencies.', icon: FileSearch },
  { title: 'Extraction identification', description: 'Determining extraction support from SAP metadata and source evidence.', icon: Activity },
  { title: 'Wrapper management', description: 'Creating, validating, and tracking extraction wrappers.', icon: Boxes },
];

const workflow = [
  'Business requirement', 'CDS discovery', 'CDS selection', 'Field & metadata retrieval',
  'Source analysis', 'Dependency analysis', 'Extraction validation',
  'Wrapper generation*', 'SAP activation verification', 'CDS-to-wrapper mapping',
];

const intelligence = [
  'Business requirement understanding', 'CDS view discovery', 'Technical field identification',
  'Metadata-grounded source analysis', 'Dependency identification', 'Extraction status classification',
  'Parameter dependency detection',
];

const sapWorkflow = [
  'SAP ADT integration', 'CDS source retrieval', 'Wrapper generation', 'Parameter handling',
  'Repository object creation', 'Activation and read-back verification', 'CDS-to-wrapper mapping',
];

const advantages = [
  'Reduces manual CDS discovery effort', 'Structures CDS metadata analysis',
  'Identifies extraction-enabled views', 'Avoids unnecessary wrapper creation',
  'Simplifies wrapper tracking', 'Shows SAP activation outcomes',
];

const projectValue = [
  'Faster identification of relevant CDS views', 'Clearer view of fields and dependencies',
  'Better extraction readiness visibility', 'Actual CDS-to-wrapper relationships',
  'Technical results grounded in SAP metadata',
];

const extensionAreas = [
  'Additional SAP business domains', 'More CDS metadata sources', 'Advanced dependency analysis',
  'Further extraction validation', 'Improved parameter handling', 'Additional SAP automation',
];

function SectionTitle({ number, children }: { number: string; children: React.ReactNode }) {
  return <div className="mb-2 flex items-center gap-2 border-b border-[#C9DDF1] pb-1.5">
    <span className="text-[9px] font-extrabold tracking-widest text-[#0A6ED1]">{number}</span>
    <h2 className="text-[11px] font-extrabold uppercase tracking-[0.12em] text-[#14365A]">{children}</h2>
  </div>;
}

function BulletList({ items }: { items: string[] }) {
  return <ul className="space-y-1">{items.map((item) => <li key={item} className="flex gap-1.5 text-[10px] leading-[1.35] text-[#465B72]">
    <CheckCircle2 className="mt-px h-3 w-3 shrink-0 text-[#0A6ED1]" />{item}
  </li>)}</ul>;
}

export const AboutProject: React.FC<AboutProjectProps> = ({ onBack }) => (
  <article className="project-overview mx-auto max-w-[1400px] overflow-hidden rounded-xl border border-[#D7E2EE] bg-white text-[#19334D] shadow-sm">
    <header className="relative overflow-hidden bg-[#102B4E] px-5 py-4 text-white sm:px-7 sm:py-5">
      <div className="absolute -right-10 -top-24 h-64 w-64 rounded-full border-[30px] border-white/[0.035]" />
      <div className="relative flex flex-wrap items-center justify-between gap-3">
        <div className="max-w-4xl">
          <div className="mb-1 flex items-center gap-2 text-[9px] font-bold uppercase tracking-[0.2em] text-blue-200"><Workflow className="h-3.5 w-3.5" /> Project overview</div>
          <h1 className="text-xl font-extrabold leading-tight tracking-[0.045em] sm:text-2xl">SAP CDS INTELLIGENCE &amp; AUTOMATION AGENT</h1>
          <p className="mt-1 text-[11px] font-medium text-blue-100 sm:text-xs">AI-Powered SAP CDS Discovery, Metadata Analysis and Extraction Wrapper Automation</p>
        </div>
        <button type="button" onClick={onBack} className="inline-flex shrink-0 items-center gap-1.5 rounded-lg border border-white/20 bg-white/10 px-3 py-2 text-[10px] font-semibold text-white transition hover:bg-white/20">
          <ArrowLeft className="h-3.5 w-3.5" /> Back to Dashboard
        </button>
      </div>
    </header>

    <div className="space-y-3.5 p-4 sm:p-5">
      <section className="grid gap-3 md:grid-cols-[1.5fr_1fr]">
        <div className="rounded-lg border border-[#D6E5F3] bg-[#F5FAFF] px-3.5 py-3">
          <SectionTitle number="01">Executive summary</SectionTitle>
          <p className="text-[10px] leading-[1.55] text-[#40566D] sm:text-[11px]">The SAP CDS Intelligence Agent automates discovery and analysis of SAP Core Data Services views using business requirements and authoritative SAP metadata. It retrieves CDS definitions, analyzes fields and dependencies, identifies data extraction capabilities, and supports extraction wrapper generation and SAP activation verification.</p>
        </div>
        <div className="rounded-lg border border-[#D6E5F3] bg-white px-3.5 py-3">
          <SectionTitle number="02">Project objective</SectionTitle>
          <p className="text-[10px] leading-[1.55] text-[#40566D] sm:text-[11px]">Bring CDS discovery, field and dependency analysis, extraction assessment, and wrapper management into one SAP-connected workflow, ending with verified original-to-wrapper mapping results.</p>
        </div>
      </section>

      <section>
        <SectionTitle number="03">Solution landscape</SectionTitle>
        <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2 lg:grid-cols-5">
          {landscape.map(({ title, icon: Icon, rows }, index) => <div key={title} className="relative rounded-lg border border-[#D8E5F1] bg-[#FBFDFF] px-2.5 py-2">
            <div className="mb-1.5 flex items-center gap-1.5 text-[#0A6ED1]"><Icon className="h-3.5 w-3.5" /><h3 className="text-[9px] font-extrabold uppercase tracking-wide text-[#163A60]">{title}</h3></div>
            <ul className="space-y-1">{rows.map((row) => <li key={row} className="border-l-2 border-[#B7D6F2] pl-1.5 text-[9px] leading-tight text-[#53687D]">{row}</li>)}</ul>
            {index < landscape.length - 1 && <ArrowRight className="absolute -right-2.5 top-1/2 z-10 hidden h-4 w-4 -translate-y-1/2 rounded-full bg-white text-[#0A6ED1] lg:block" />}
          </div>)}
        </div>
      </section>

      <section>
        <SectionTitle number="04">Why manual CDS discovery is difficult</SectionTitle>
        <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2 xl:grid-cols-4">
          {challenges.map(({ title, description, icon: Icon }) => <div key={title} className="flex gap-2 rounded-lg border border-[#D8E5F1] bg-white px-2.5 py-2">
            <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-[#EAF4FD] text-[#0A6ED1]"><Icon className="h-3.5 w-3.5" /></span>
            <div><h3 className="text-[9px] font-bold text-[#193A5C]">{title}</h3><p className="mt-0.5 text-[9px] leading-[1.35] text-[#5A6D80]">{description}</p></div>
          </div>)}
        </div>
      </section>

      <section>
        <SectionTitle number="05">End-to-end agent workflow</SectionTitle>
        <div className="grid grid-cols-2 gap-x-1.5 gap-y-1 sm:grid-cols-5 xl:grid-cols-10">
          {workflow.map((step, index) => <div key={step} className="relative flex min-h-[48px] items-center gap-1.5 rounded-md border border-[#D7E4F0] bg-[#F8FBFE] px-1.5 py-1.5">
            <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-[#0A6ED1] text-[9px] font-extrabold text-white">{index + 1}</span>
            <span className="text-[8px] font-semibold leading-[1.25] text-[#40566D]">{step}</span>
            {index < workflow.length - 1 && <ArrowRight className="absolute -right-2.5 z-10 hidden h-3 w-3 text-[#0A6ED1] xl:block" />}
          </div>)}
        </div>
        <p className="mt-1 text-[8px] text-[#75869A]">*Wrapper generation is considered when extraction status and workflow rules call for it.</p>
      </section>

      <section className="grid gap-3 lg:grid-cols-2">
        <div className="rounded-lg border border-[#D8E5F1] px-3 py-2.5">
          <SectionTitle number="06A">Agent pipeline · automated intelligence</SectionTitle>
          <BulletList items={intelligence} />
        </div>
        <div className="rounded-lg border border-[#D8E5F1] px-3 py-2.5">
          <SectionTitle number="06B">SAP-orchestrated workflow</SectionTitle>
          <BulletList items={sapWorkflow} />
        </div>
      </section>

      <section className="grid gap-3 lg:grid-cols-2">
        <div className="rounded-lg border border-[#D8E5F1] bg-[#FBFDFF] px-3 py-2.5">
          <SectionTitle number="07A">Business advantages</SectionTitle>
          <BulletList items={advantages} />
        </div>
        <div className="rounded-lg border border-[#D8E5F1] bg-[#FBFDFF] px-3 py-2.5">
          <SectionTitle number="07B">Expected project value</SectionTitle>
          <BulletList items={projectValue} />
        </div>
      </section>

      <section className="rounded-lg border border-[#D8E5F1] bg-[#F3F8FD] px-3 py-2.5">
        <div className="flex flex-wrap items-start gap-x-5 gap-y-2">
          <div className="min-w-[130px]"><SectionTitle number="08">Built to extend</SectionTitle><p className="text-[8px] leading-tight text-[#667B90]">Potential extension areas</p></div>
          <ul className="grid flex-1 grid-cols-2 gap-x-4 gap-y-1 sm:grid-cols-3 xl:grid-cols-6">{extensionAreas.map((item) => <li key={item} className="flex gap-1 text-[9px] leading-[1.3] text-[#52687D]"><GitBranch className="mt-px h-3 w-3 shrink-0 text-[#0A6ED1]" />{item}</li>)}</ul>
        </div>
      </section>
    </div>

    <footer className="flex flex-wrap items-center justify-between gap-2 border-t border-[#D8E3EE] bg-[#F8FAFC] px-4 py-2 text-[8px] font-semibold uppercase tracking-[0.12em] text-[#75869A] sm:px-5">
      <span>SAP CDS Intelligence &amp; Automation Agent</span>
      <span>Project overview · Confidential</span>
      <span className="inline-flex items-center gap-1"><ShieldCheck className="h-3 w-3" /> Metadata-grounded workflow</span>
    </footer>
  </article>
);

export default AboutProject;
