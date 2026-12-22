import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertCircle,
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Code2,
  Copy,
  Database,
  Download,
  FileSpreadsheet,
  FileText,
  GitBranch,
  Layers,
  Loader2,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Upload,
  Wand2,
  XCircle,
} from 'lucide-react';
import {
  AnalyticalApiError,
  analyzeRequirement,
  createLLMAnalyticalPlan,
  directSearch,
  fetchAnalyticalADTStatus,
  fetchResolvedViewMetadata,
  generateLLMAnalyticalCode,
  importRequirementsFile,
  pushAnalyticalToADT,
  runDiscovery,
  validateLLMAnalyticalCode,
} from '../../services/api';
import {
  CDSCandidate,
  CDSMetadataResolutionResponse,
  CDSViewMetadata,
  HealthStatus,
  RequirementAnalysisResult,
  SharedAnalyticalContext,
} from '../../types';

const FLOW_STEPS = [
  { id: 0, label: 'Requirement', icon: FileText },
  { id: 1, label: 'Discover Views', icon: Database },
  { id: 2, label: 'AI Plan & Verify', icon: Sparkles },
  { id: 3, label: 'Code & Validate', icon: Code2 },
  { id: 4, label: 'Push to Eclipse', icon: Upload },
] as const;

type GroupFieldSelection = {
  business_field: string;
  actual_field: string;
  field_label: string;
  data_type: string;
  is_key: boolean;
  evidence_status: string;
  coverage_type: string;
};

type GroupCalculatedMeasure = {
  name: string;
  field_type: string;
  classification?: string;
  formula?: string;
  underlying_concepts: string[];
  status: string;
  verified_operands: string[];
  missing_operands: string[];
};

type DiscoveredCDSGroup = {
  group_id: string;
  label: string;
  group_type: 'Single CDS' | 'Multi CDS';
  views: string[];
  coverage_pct: number;
  confidence_score: number;
  matched_count: number;
  missing_base_fields: string[];
  missing_kpis: string[];
  fields_by_view: Record<string, GroupFieldSelection[]>;
  calculated_measures: GroupCalculatedMeasure[];
  kpi_count: number;
  computable_kpi_count: number;
  is_set_cover?: boolean;
  join_status: string;
  join_summary: string;
};

type CodeValidationResult = {
  valid: boolean;
  sap_release: string;
  errors: string[];
  warnings: string[];
  cube_errors: string[];
  cube_warnings: string[];
  query_errors: string[];
  query_warnings: string[];
};

type ADTStatus = {
  write_enabled: boolean;
  reason: string | null;
  sap_system_id: string;
  sap_client: string;
  default_package: string;
  eligible_transports: Array<{
    number: string;
    description?: string;
    owner?: string;
    status?: string;
  }>;
};

type PushResult = {
  success: boolean;
  package: string;
  transport_request: string;
  cube: {
    name: string;
    success: boolean;
    shell_created: boolean;
    source_uploaded: boolean;
    source_verified: boolean;
    activation_status: string;
    object_url: string;
    errors: string[];
  };
  query: {
    name: string;
    success: boolean;
    shell_created: boolean;
    source_uploaded: boolean;
    source_verified: boolean;
    activation_status: string;
    object_url: string;
    errors: string[];
  } | null;
  message: string;
};

interface Props {
  health: HealthStatus | null;
  sharedContext: SharedAnalyticalContext;
  onBackToPipeline: () => void;
}

function formatError(err: unknown): string {
  if (err instanceof AnalyticalApiError) {
    return `${err.message}`;
  }
  if (err instanceof Error) return err.message;
  return String(err);
}

function downloadTextFile(filename: string, content: string) {
  const blob = new Blob([content], { type: 'text/plain;charset=utf-8' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

export const AnalyticalCDSWorkflowPanel: React.FC<Props> = ({
  health,
  sharedContext,
  onBackToPipeline,
}) => {
  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const autoDiscoveryKeyRef = useRef<string>('');

  const [step, setStep] = useState<number>(0);
  const [errorBanner, setErrorBanner] = useState<string | null>(null);
  const [infoBanner, setInfoBanner] = useState<string | null>(null);

  // Step 1: Requirement
  const defaultRelease: '2023' | '2025' = health?.sap_connector?.s4hana_release?.includes('2025')
    ? '2025'
    : '2023';
  const [sapRelease, setSapRelease] = useState<'2023' | '2025'>(defaultRelease);
  const [inputMode, setInputMode] = useState<'TEXT' | 'FILE'>('TEXT');
  const [reqText, setReqText] = useState<string>(sharedContext.requirementText || '');
  const [domainsInput, setDomainsInput] = useState<string>(
    sharedContext.selectedDomains.length > 0 ? sharedContext.selectedDomains.join(', ') : 'Sales'
  );
  const [reqAnalysis, setReqAnalysis] = useState<RequirementAnalysisResult | null>(
    sharedContext.requirementAnalysis
  );
  const [uploadedFileName, setUploadedFileName] = useState<string>('');
  const [isAnalyzingReq, setIsAnalyzingReq] = useState<boolean>(false);
  const [showReqFields, setShowReqFields] = useState<boolean>(false);

  // Step 2: Discovery
  const [extraCandidates, setExtraCandidates] = useState<CDSCandidate[]>([]);
  const [resolvedMetaByView, setResolvedMetaByView] = useState<
    Record<string, CDSMetadataResolutionResponse>
  >({});
  const [metaLoadingByView, setMetaLoadingByView] = useState<Record<string, boolean>>({});
  const [metaErrorByView, setMetaErrorByView] = useState<Record<string, string>>({});
  const [discoveredGroups, setDiscoveredGroups] = useState<DiscoveredCDSGroup[]>([]);
  const [activeGroupId, setActiveGroupId] = useState<string | null>(null);
  const [expandedGroupId, setExpandedGroupId] = useState<string | null>(null);
  const [selectedViewNames, setSelectedViewNames] = useState<string[]>([]);
  const [isAutoDiscovering, setIsAutoDiscovering] = useState<boolean>(false);
  const [autoDiscoveryStage, setAutoDiscoveryStage] = useState<string>('');
  const [autoDiscoverySummary, setAutoDiscoverySummary] = useState<string>('');

  // Step 3: LLM Plan & Verify
  const [llmPlan, setLlmPlan] = useState<Record<string, any> | null>(null);
  const [isGeneratingPlan, setIsGeneratingPlan] = useState<boolean>(false);
  const [planFeedback, setPlanFeedback] = useState<string>('');
  const [desiredCubeName, setDesiredCubeName] = useState<string>('');
  const [desiredQueryName, setDesiredQueryName] = useState<string>('');

  // Step 4: Code Generation & Validation
  const [cubeName, setCubeName] = useState<string>('');
  const [queryName, setQueryName] = useState<string>('');
  const [cubeDDL, setCubeDDL] = useState<string>('');
  const [queryDDL, setQueryDDL] = useState<string>('');
  const [codeExplanation, setCodeExplanation] = useState<string>('');
  const [codeModelUsed, setCodeModelUsed] = useState<string>('');
  const [codeValidation, setCodeValidation] = useState<CodeValidationResult | null>(null);
  const [activeCodeTab, setActiveCodeTab] = useState<'CUBE' | 'QUERY'>('CUBE');
  const [isGeneratingCode, setIsGeneratingCode] = useState<boolean>(false);
  const [isValidatingCode, setIsValidatingCode] = useState<boolean>(false);
  const [codeFeedback, setCodeFeedback] = useState<string>('');
  const [copiedKey, setCopiedKey] = useState<'CUBE' | 'QUERY' | null>(null);

  // Step 5: Push to Eclipse (SAP ADT)
  const [adtStatus, setAdtStatus] = useState<ADTStatus | null>(null);
  const [isLoadingADT, setIsLoadingADT] = useState<boolean>(false);
  const [sapPackage, setSapPackage] = useState<string>('ZTRAINING_2026');
  const [transportRequest, setTransportRequest] = useState<string>('');
  const [activateOnPush, setActivateOnPush] = useState<boolean>(true);
  const [pushConfirmed, setPushConfirmed] = useState<boolean>(false);
  const [isPushing, setIsPushing] = useState<boolean>(false);
  const [pushResult, setPushResult] = useState<PushResult | null>(null);

  useEffect(() => {
    if (!reqText && sharedContext.requirementText) {
      setReqText(sharedContext.requirementText);
    }
    if (!reqAnalysis && sharedContext.requirementAnalysis) {
      setReqAnalysis(sharedContext.requirementAnalysis);
    }
  }, [sharedContext.requirementText, sharedContext.requirementAnalysis, reqText, reqAnalysis]);

  const allCandidates = useMemo(() => {
    const map = new Map<string, CDSCandidate>();
    for (const c of [...sharedContext.candidates, ...extraCandidates]) {
      if (!c?.view_name) continue;
      const key = c.view_name.toUpperCase();
      const resolved = resolvedMetaByView[key]?.metadata;
      const merged: CDSCandidate = resolved ? { ...c, structured_metadata: resolved } : c;
      if (!map.has(key) || resolved || !map.get(key)?.structured_metadata) {
        map.set(key, merged);
      }
    }
    return Array.from(map.values());
  }, [sharedContext.candidates, extraCandidates, resolvedMetaByView]);

  const selectedViewsWithMeta = useMemo<CDSViewMetadata[]>(() => {
    const out: CDSViewMetadata[] = [];
    for (const vn of selectedViewNames) {
      const key = vn.toUpperCase();
      const meta =
        resolvedMetaByView[key]?.metadata ||
        allCandidates.find((c) => c.view_name.toUpperCase() === key)?.structured_metadata;
      if (meta && (meta.fields || []).length > 0) out.push(meta);
    }
    return out;
  }, [selectedViewNames, resolvedMetaByView, allCandidates]);

  const missingMetadataViews = useMemo(
    () =>
      selectedViewNames.filter((vn) => {
        const key = vn.toUpperCase();
        const meta =
          resolvedMetaByView[key]?.metadata ||
          allCandidates.find((c) => c.view_name.toUpperCase() === key)?.structured_metadata;
        return !meta || (meta.fields || []).length === 0;
      }),
    [selectedViewNames, resolvedMetaByView, allCandidates]
  );

  const loadMetadataForView = useCallback(async (viewName: string) => {
    const key = viewName.trim().toUpperCase();
    if (!key) return;
    setMetaLoadingByView((prev) => ({ ...prev, [key]: true }));
    setMetaErrorByView((prev) => {
      const next = { ...prev };
      delete next[key];
      return next;
    });
    try {
      const resolved = await fetchResolvedViewMetadata(viewName.trim());
      setResolvedMetaByView((prev) => ({ ...prev, [key]: resolved }));
    } catch (err) {
      setMetaErrorByView((prev) => ({ ...prev, [key]: formatError(err) }));
    } finally {
      setMetaLoadingByView((prev) => ({ ...prev, [key]: false }));
    }
  }, []);

  const runAutoDiscovery = useCallback(
    async (analysis: RequirementAnalysisResult, rawRequirement: string, force = false) => {
      const key = [
        analysis.domain || '',
        ...(analysis.required_fields || []).map((f) => f.name).sort(),
        ...(analysis.detected_tables || []).map((t) => t.toUpperCase()).sort(),
      ].join('|');
      if (!force && autoDiscoveryKeyRef.current === key) return;
      autoDiscoveryKeyRef.current = key;

      setIsAutoDiscovering(true);
      setErrorBanner(null);
      setAutoDiscoveryStage('Finding best BASIC SAP CDS view groups...');
      setAutoDiscoverySummary('');

      try {
        const domains =
          analysis.domains && analysis.domains.length > 0
            ? analysis.domains
            : domainsInput
                .split(',')
                .map((d) => d.trim())
                .filter(Boolean);

        const discoveredMap = new Map<string, CDSCandidate>();
        const addCand = (rawName: string, rec: Record<string, unknown>, score = 0) => {
          const clean = rawName.trim().toUpperCase();
          if (!clean) return;
          const prev = discoveredMap.get(clean);
          if (!prev || score > prev.confidence_score) {
            discoveredMap.set(clean, {
              view_name: clean,
              description: String(rec.description || rec.label || prev?.description || ''),
              layer: (String(rec.layer || rec.classification || prev?.layer || 'BASIC').toUpperCase() as CDSCandidate['layer']) || 'BASIC',
              release_status: String(rec.release_status || 'UNKNOWN'),
              confidence_score: score,
              source_tables: Array.isArray(rec.source_tables) ? (rec.source_tables as string[]) : [],
              associations: Array.isArray(rec.associations) ? (rec.associations as string[]) : [],
              available_fields: [],
              key_fields: [],
              is_extendable: false,
            });
          }
        };

        const nextGroups: DiscoveredCDSGroup[] = [];
        const discRes = await runDiscovery(
          rawRequirement.trim() || analysis.entities.join(', ') || analysis.domain || 'Analytical CDS',
          (analysis.required_fields || []).map((rf) => ({
            name: rf.name,
            variants: rf.variants?.length ? rf.variants : [rf.name],
            field_type: rf.field_type || 'DIRECT',
            semantic_type: rf.semantic_type || undefined,
            classification: rf.classification || undefined,
            underlying_concepts: rf.underlying_concepts || [],
            calculation_approach: rf.calculation_approach || '',
          })),
          'fast',
          true,
          domains.length > 0 ? domains : undefined,
          false,
          false,
          true
        );

        const rawCands = Array.isArray(discRes?.candidates) ? discRes.candidates : [];
        const multiCands = Array.isArray(discRes?.multi_cds_candidates) ? discRes.multi_cds_candidates : [];
        const singleCands = Array.isArray(discRes?.single_cds_candidates) ? discRes.single_cds_candidates : [];

        const pool: Array<Record<string, unknown>> = [];
        const poolSeen = new Set<string>();
        const pushPool = (item: unknown) => {
          if (!item || typeof item !== 'object') return;
          const rec = item as Record<string, unknown>;
          const k = Array.isArray(rec.views) && rec.views.length > 0
            ? (rec.views as string[]).map((v) => String(v).trim().toUpperCase()).sort().join('+')
            : String(rec.cds_name || rec.view_name || '').trim().toUpperCase();
          if (!k || poolSeen.has(k)) return;
          poolSeen.add(k);
          pool.push(rec);
        };
        for (const m of multiCands.slice(0, 12)) pushPool(m);
        for (const s of singleCands.slice(0, 10)) pushPool(s);
        for (const r of rawCands.slice(0, 15)) pushPool(r);

        const seenGroups = new Set<string>();
        for (const rec of pool) {
          const views = Array.isArray(rec.views)
            ? (rec.views as string[]).map((v) => String(v).trim().toUpperCase()).filter(Boolean)
            : typeof rec.cds_name === 'string'
              ? rec.cds_name.split(' + ').map((v) => v.trim().toUpperCase()).filter(Boolean)
              : [];
          if (views.length === 0) continue;
          const isMulti = views.length > 1;
          const gid = `${isMulti ? 'MULTI' : 'SINGLE'}:${views.join('+')}`;
          const covPct = typeof rec.coverage_pct === 'number' ? rec.coverage_pct : 0;
          const missingBase = Array.isArray(rec.missing_base_fields)
            ? rec.missing_base_fields.map(String)
            : Array.isArray(rec.missing_fields)
              ? rec.missing_fields.map(String)
              : [];
          const missingKpis = Array.isArray(rec.missing_kpis) ? rec.missing_kpis.map(String) : [];
          const calcMeasures = Array.isArray(rec.calculated_measures)
            ? (rec.calculated_measures as GroupCalculatedMeasure[])
            : [];
          const fieldsByView =
            rec.fields_by_view && typeof rec.fields_by_view === 'object'
              ? (rec.fields_by_view as Record<string, GroupFieldSelection[]>)
              : {};
          const joinPath = Array.isArray(rec.join_path) ? rec.join_path : [];
          const joinSummary = joinPath
            .map((jp: Record<string, unknown>) =>
              `${String(jp.left_view || '')}.${String(jp.left_field || '')} = ${String(jp.right_view || '')}.${String(jp.right_field || '')}`
            )
            .filter(Boolean)
            .join(' ; ');

          const multiCount = nextGroups.filter((g) => g.group_type === 'Multi CDS').length;
          const singleCount = nextGroups.filter((g) => g.group_type === 'Single CDS').length;
          if (!seenGroups.has(gid) && nextGroups.length < 9 && ((isMulti && multiCount < 6) || (!isMulti && singleCount < 3))) {
            seenGroups.add(gid);
            nextGroups.push({
              group_id: gid,
              label: views.join(' + '),
              group_type: isMulti ? 'Multi CDS' : 'Single CDS',
              views,
              coverage_pct: covPct,
              confidence_score: covPct,
              matched_count: Array.isArray(rec.matched_fields) ? rec.matched_fields.length : 0,
              missing_base_fields: missingBase,
              missing_kpis: missingKpis,
              fields_by_view: fieldsByView,
              calculated_measures: calcMeasures,
              kpi_count: typeof rec.kpi_count === 'number' ? rec.kpi_count : calcMeasures.length,
              computable_kpi_count:
                typeof rec.computable_kpi_count === 'number'
                  ? rec.computable_kpi_count
                  : calcMeasures.filter(
                      (c) => c.status === 'COMPUTABLE_FROM_GROUP' || c.status === 'DIRECTLY_IN_VIEW'
                    ).length,
              is_set_cover: Boolean(rec.is_set_cover),
              join_status: String(rec.join_status || (isMulti ? 'Join Required' : 'No Join')),
              join_summary: joinSummary,
            });
          }
          for (const vn of views) addCand(vn, rec, covPct);
        }

        nextGroups.sort((a, b) => {
          if (b.coverage_pct !== a.coverage_pct) return b.coverage_pct - a.coverage_pct;
          if (a.group_type !== b.group_type) return a.group_type === 'Multi CDS' ? -1 : 1;
          return a.views.length - b.views.length;
        });

        // Fallback table lookup if discovery returned nothing
        if (discoveredMap.size === 0) {
          const terms = Array.from(
            new Set([...(analysis.detected_views || []), ...(analysis.detected_tables || []).slice(0, 5)])
          ).filter(Boolean);
          const lookups = await Promise.allSettled(terms.map((t) => directSearch(t)));
          for (const outcome of lookups) {
            if (outcome.status === 'fulfilled' && Array.isArray(outcome.value)) {
              for (const raw of outcome.value.slice(0, 5)) {
                const r = raw as Record<string, unknown>;
                const vn = String(r.cds_name || r.view_name || '');
                if (vn) addCand(vn, r, 0);
              }
            }
          }
        }

        const priorityViews = nextGroups.slice(0, 3).flatMap((g) => g.views);
        const listMap = new Map<string, CDSCandidate>();
        for (const vn of priorityViews) {
          const c = discoveredMap.get(vn.toUpperCase());
          if (c) listMap.set(c.view_name, c);
        }
        for (const c of Array.from(discoveredMap.values()).sort((a, b) => b.confidence_score - a.confidence_score)) {
          if (listMap.size >= 15) break;
          if (!listMap.has(c.view_name)) listMap.set(c.view_name, c);
        }
        const discoveredList = Array.from(listMap.values());
        setExtraCandidates(discoveredList);
        setDiscoveredGroups(nextGroups);

        const resolveOrder = Array.from(
          new Set([...priorityViews, ...discoveredList.map((d) => d.view_name)])
        ).slice(0, 12);
        if (resolveOrder.length > 0) {
          setAutoDiscoveryStage(`Resolving metadata for ${resolveOrder.length} CDS view(s)...`);
          const flags: Record<string, boolean> = {};
          resolveOrder.forEach((v) => {
            flags[v.toUpperCase()] = true;
          });
          setMetaLoadingByView((prev) => ({ ...prev, ...flags }));
          const outcomes = await Promise.allSettled(resolveOrder.map((v) => fetchResolvedViewMetadata(v)));
          const nextRes: Record<string, CDSMetadataResolutionResponse> = {};
          const nextErr: Record<string, string> = {};
          const doneFlags: Record<string, boolean> = {};
          const readyNames: string[] = [];
          outcomes.forEach((o, i) => {
            const vn = resolveOrder[i];
            const k = vn.toUpperCase();
            doneFlags[k] = false;
            if (o.status === 'fulfilled') {
              nextRes[k] = o.value;
              if ((o.value.metadata?.fields || []).length > 0) readyNames.push(vn);
            } else {
              nextErr[k] = formatError(o.reason);
            }
          });
          setResolvedMetaByView((prev) => ({ ...prev, ...nextRes }));
          setMetaErrorByView((prev) => ({ ...prev, ...nextErr }));
          setMetaLoadingByView((prev) => ({ ...prev, ...doneFlags }));

          const readySet = new Set(readyNames.map((n) => n.toUpperCase()));
          const bestGroup = nextGroups.find(
            (g) => g.views.length > 0 && g.views.every((v) => readySet.has(v.toUpperCase()))
          );
          if (bestGroup) {
            setActiveGroupId(bestGroup.group_id);
            setSelectedViewNames(bestGroup.views);
            setAutoDiscoverySummary(
              `Found ${nextGroups.length} candidate group(s). Best group pre-selected: ${bestGroup.label} (${bestGroup.coverage_pct.toFixed(0)}% coverage).`
            );
          } else if (readyNames.length > 0) {
            setSelectedViewNames(readyNames.slice(0, 4));
            setAutoDiscoverySummary(
              `Resolved metadata for ${readyNames.length} CDS view(s). Review selection and generate the AI plan.`
            );
          }
        }
        setAutoDiscoveryStage('');
      } catch (err) {
        setErrorBanner(formatError(err));
        setAutoDiscoveryStage('');
      } finally {
        setIsAutoDiscovering(false);
      }
    },
    [domainsInput]
  );

  // Step 1 Actions
  const handleAnalyzeText = async () => {
    if (!reqText.trim()) return;
    setIsAnalyzingReq(true);
    setErrorBanner(null);
    setInfoBanner(null);
    try {
      const domains = domainsInput.split(',').map((d) => d.trim()).filter(Boolean);
      const res = await analyzeRequirement({
        requirement: reqText.trim(),
        business_domains: domains,
        source_type: 'PLAIN_TEXT',
        use_llm_enrichment: true,
      });
      setReqAnalysis(res);
      setLlmPlan(null);
      setCubeDDL('');
      setQueryDDL('');
      setCodeValidation(null);
      setPushResult(null);
      autoDiscoveryKeyRef.current = '';
      setStep(1);
      void runAutoDiscovery(res, reqText.trim(), true);
    } catch (err) {
      setErrorBanner(formatError(err));
    } finally {
      setIsAnalyzingReq(false);
    }
  };

  const handleUploadFile = async (file: File | null) => {
    if (!file) return;
    setIsAnalyzingReq(true);
    setErrorBanner(null);
    setInfoBanner(null);
    setUploadedFileName(file.name);
    try {
      const domains = domainsInput.split(',').map((d) => d.trim()).filter(Boolean);
      const res = await importRequirementsFile(file, {
        businessDomains: domains,
        useLlmEnrichment: true,
      });
      const combinedText =
        (res.analysis.requirement_results || [])
          .map((r) => r.paragraph_text || '')
          .filter(Boolean)
          .join('\n\n') || reqText.trim() || res.filename;
      setReqText(combinedText);
      setReqAnalysis(res.analysis);
      setLlmPlan(null);
      setCubeDDL('');
      setQueryDDL('');
      setCodeValidation(null);
      setPushResult(null);
      autoDiscoveryKeyRef.current = '';
      setStep(1);
      void runAutoDiscovery(res.analysis, combinedText, true);
    } catch (err) {
      setErrorBanner(formatError(err));
    } finally {
      setIsAnalyzingReq(false);
      if (fileInputRef.current) fileInputRef.current.value = '';
    }
  };

  // Step 3 Action: Generate / Refine AI Plan from REAL CDS metadata
  const handleGenerateAIPlan = async (withFeedback = false, feedbackOverride?: string) => {
    if (selectedViewsWithMeta.length === 0) {
      setErrorBanner('Select at least one CDS view with resolved metadata.');
      return;
    }
    setIsGeneratingPlan(true);
    setErrorBanner(null);
    setInfoBanner(null);
    try {
      const activeGroup = discoveredGroups.find((g) => g.group_id === activeGroupId) || null;
      const effectiveFeedback = withFeedback
        ? (feedbackOverride ?? planFeedback).trim() || undefined
        : undefined;
      const plan = await createLLMAnalyticalPlan({
        requirement_text: reqText.trim() || reqAnalysis?.domain || 'Analytical CDS Model',
        discovered_views: selectedViewsWithMeta,
        sap_release: sapRelease,
        cube_name: desiredCubeName.trim() || undefined,
        query_name: desiredQueryName.trim() || undefined,
        user_feedback: effectiveFeedback,
        previous_plan: withFeedback && llmPlan ? llmPlan : undefined,
        requirement_analysis: reqAnalysis ? (reqAnalysis as unknown as Record<string, any>) : null,
        fields_by_view_hints: activeGroup ? activeGroup.fields_by_view : undefined,
        join_hints: activeGroup?.join_summary || undefined,
      });
      setLlmPlan(plan);
      setCubeName(String(plan.cube_name || desiredCubeName || 'ZI_ANALYTICS_CUBE'));
      setQueryName(String(plan.query_name || desiredQueryName || 'ZC_ANALYTICS_Q'));
      setCubeDDL('');
      setQueryDDL('');
      setCodeValidation(null);
      setPushResult(null);
      setPlanFeedback('');
      setInfoBanner(
        `AI plan generated via ${plan.model_used || 'Gemini'} with ${(plan.calculated_kpis || []).length} KPI formula(s). Review and approve to generate ABAP CDS code.`
      );
      setStep(2);
    } catch (err) {
      setErrorBanner(formatError(err));
    } finally {
      setIsGeneratingPlan(false);
    }
  };

  // Step 4 Action: Generate / Refine / Auto-Fix ABAP CDS DDL
  const handleGenerateCode = async (opts?: { autoFix?: boolean; feedback?: string }) => {
    if (!llmPlan) return;
    setIsGeneratingCode(true);
    setErrorBanner(null);
    setInfoBanner(null);
    try {
      const res = await generateLLMAnalyticalCode({
        approved_plan: { ...llmPlan, cube_name: cubeName || llmPlan.cube_name, query_name: queryName || llmPlan.query_name },
        discovered_views: selectedViewsWithMeta,
        sap_release: sapRelease,
        user_feedback: opts?.feedback || undefined,
        validation_errors: opts?.autoFix ? codeValidation?.errors || [] : undefined,
        current_cube_ddl: opts?.autoFix || opts?.feedback ? cubeDDL : undefined,
        current_query_ddl: opts?.autoFix || opts?.feedback ? queryDDL : undefined,
      });
      setCubeName(res.cube_cds_name);
      setQueryName(res.query_cds_name);
      setCubeDDL(res.cube_ddl_source);
      setQueryDDL(res.query_ddl_source);
      setCodeExplanation(res.explanation || '');
      setCodeModelUsed(res.model_used || '');
      setCodeValidation(res.syntax_validation);
      setCodeFeedback('');
      setPushResult(null);
      setInfoBanner(
        res.syntax_validation.valid
          ? `Generated Cube '${res.cube_cds_name}' and Query '${res.query_cds_name}' — static ABAP CDS checks passed.`
          : `Code generated with ${res.syntax_validation.errors.length} syntax issue(s). Click Auto-Fix with LLM or edit directly.`
      );
      setStep(3);
    } catch (err) {
      setErrorBanner(formatError(err));
    } finally {
      setIsGeneratingCode(false);
    }
  };

  const handleRevalidateCode = async () => {
    setIsValidatingCode(true);
    setErrorBanner(null);
    try {
      const val = await validateLLMAnalyticalCode({
        cube_name: cubeName,
        cube_ddl: cubeDDL,
        query_name: queryName,
        query_ddl: queryDDL,
        discovered_views: selectedViewsWithMeta,
        sap_release: sapRelease,
      });
      setCodeValidation(val);
      setInfoBanner(
        val.valid
          ? 'Validation passed: Cube and Analytical Query follow modern ABAP CDS syntax.'
          : `Validation found ${val.errors.length} error(s).`
      );
    } catch (err) {
      setErrorBanner(formatError(err));
    } finally {
      setIsValidatingCode(false);
    }
  };

  const handleLoadADTStatus = useCallback(async () => {
    setIsLoadingADT(true);
    try {
      const status = await fetchAnalyticalADTStatus();
      setAdtStatus(status);
      if (status.default_package) setSapPackage((p) => p || status.default_package);
      if (status.eligible_transports.length > 0) {
        setTransportRequest((prev) => prev || status.eligible_transports[0].number);
      }
    } catch (err) {
      setAdtStatus({
        write_enabled: false,
        reason: formatError(err),
        sap_system_id: health?.sap_connector?.system_id || '',
        sap_client: health?.sap_connector?.client || '',
        default_package: 'ZTRAINING_2026',
        eligible_transports: [],
      });
    } finally {
      setIsLoadingADT(false);
    }
  }, [health?.sap_connector?.client, health?.sap_connector?.system_id]);

  useEffect(() => {
    if (step === 4 && !adtStatus && !isLoadingADT) {
      void handleLoadADTStatus();
    }
  }, [step, adtStatus, isLoadingADT, handleLoadADTStatus]);

  const syncCubeName = (nextName: string) => {
    const clean = nextName.toUpperCase();
    setCubeName(clean);
    setPushConfirmed(false);
    if (clean && cubeDDL) {
      setCubeDDL((prev) => prev.replace(/\b(define\s+(?:root\s+)?view\s+entity\s+)[A-Z0-9_/]+/i, `$1${clean}`));
    }
    if (clean && queryDDL) {
      setQueryDDL((prev) => prev.replace(/\b(as\s+projection\s+on\s+)[A-Z0-9_/]+/i, `$1${clean}`));
    }
  };

  const syncQueryName = (nextName: string) => {
    const clean = nextName.toUpperCase();
    setQueryName(clean);
    setPushConfirmed(false);
    if (clean && queryDDL) {
      setQueryDDL((prev) => prev.replace(/\b(define\s+(?:transient\s+|root\s+)?view\s+entity\s+)[A-Z0-9_/]+/i, `$1${clean}`));
    }
  };

  const handlePushToADT = async (mode: 'CUBE_ONLY' | 'QUERY_ONLY' | 'BOTH' = 'BOTH') => {
    if (!pushConfirmed) return;
    if (mode === 'CUBE_ONLY' && !cubeDDL) return;
    if (mode === 'QUERY_ONLY' && !queryDDL) return;
    if (mode === 'BOTH' && (!cubeDDL || !queryDDL)) return;
    setIsPushing(true);
    setPushResult(null);
    setErrorBanner(null);
    setInfoBanner(null);
    try {
      const res = await pushAnalyticalToADT({
        cube_name: cubeName,
        cube_ddl: cubeDDL,
        query_name: queryName,
        query_ddl: queryDDL,
        package: sapPackage.trim().toUpperCase(),
        transport_request: transportRequest.trim().toUpperCase(),
        cube_description: String(llmPlan?.architecture_summary || 'Analytical Cube View').slice(0, 60),
        query_description: String(llmPlan?.architecture_summary || 'Analytical Query').slice(0, 60),
        activate: activateOnPush,
        confirmed: true,
        deployment_mode: mode,
      });
      setPushResult(res);
      if (res.success) {
        setInfoBanner(res.message);
      } else {
        setErrorBanner(res.message);
      }
    } catch (err) {
      setErrorBanner(formatError(err));
    } finally {
      setIsPushing(false);
    }
  };

  const handleCopy = async (target: 'CUBE' | 'QUERY') => {
    const text = target === 'CUBE' ? cubeDDL : queryDDL;
    try {
      await navigator.clipboard.writeText(text);
      setCopiedKey(target);
      window.setTimeout(() => setCopiedKey(null), 1600);
    } catch {
      setErrorBanner('Clipboard copy failed; select and copy manually.');
    }
  };

  const toggleViewSelection = (viewName: string) => {
    const key = viewName.toUpperCase();
    const exists = selectedViewNames.includes(viewName);
    setSelectedViewNames((prev) =>
      exists ? prev.filter((v) => v !== viewName) : [...prev, viewName]
    );
    if (!exists && !resolvedMetaByView[key]?.metadata?.fields?.length && !metaLoadingByView[key]) {
      void loadMetadataForView(viewName);
    }
  };

  const stepCompleted = [
    Boolean(reqAnalysis),
    selectedViewsWithMeta.length > 0 && Boolean(llmPlan),
    Boolean(llmPlan && cubeDDL),
    Boolean(cubeDDL && queryDDL && codeValidation?.valid),
    Boolean(pushResult?.success),
  ];

  return (
    <div className="space-y-5 max-w-6xl mx-auto">
      {/* Compact Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <button
            type="button"
            onClick={onBackToPipeline}
            className="p-2 rounded-xl border border-[#D9E4F0] bg-white hover:bg-[#F4F8FC] text-[#0F2747] transition"
            title="Back to Extraction Pipeline"
          >
            <ArrowLeft className="w-4 h-4" />
          </button>
          <div>
            <h2 className="text-lg font-bold text-[#0F2747] tracking-tight">
              Analytical CDS Studio
            </h2>
            <p className="text-xs text-[#5F7187]">
              Requirement → Discover BASIC Views → AI Plan &amp; KPIs → ABAP CDS Code → Push to Eclipse ADT
            </p>
          </div>
        </div>
        <span className="text-[11px] font-mono font-semibold px-2.5 py-1 rounded-full bg-indigo-50 border border-indigo-200 text-indigo-700">
          S/4HANA {sapRelease}
        </span>
      </div>

      {/* Clean Graphical 5-Step Progress Bar (Zero Scroll) */}
      <div className="bg-white border border-[#D9E4F0] rounded-2xl px-4 py-3.5 shadow-2xs">
        <div className="grid grid-cols-5 gap-2 relative">
          {FLOW_STEPS.map((st, idx) => {
            const Icon = st.icon;
            const isActive = step === st.id;
            const isDone = stepCompleted[st.id];
            return (
              <button
                key={st.id}
                type="button"
                onClick={() => setStep(st.id)}
                className="group flex flex-col items-center gap-1.5 relative focus:outline-none"
              >
                {idx < FLOW_STEPS.length - 1 && (
                  <div
                    className={`hidden sm:block absolute top-4 left-[calc(50%+20px)] w-[calc(100%-40px)] h-0.5 transition ${
                      isDone ? 'bg-[#00A878]' : 'bg-[#D9E4F0]'
                    }`}
                  />
                )}
                <div
                  className={`relative z-10 w-8 h-8 rounded-full flex items-center justify-center border-2 transition ${
                    isActive
                      ? 'bg-[#0A6ED1] border-[#0A6ED1] text-white shadow-sm'
                      : isDone
                        ? 'bg-[#00A878] border-[#00A878] text-white'
                        : 'bg-white border-[#D9E4F0] text-[#5F7187] group-hover:border-[#0A6ED1]/60'
                  }`}
                >
                  {isDone && !isActive ? (
                    <Check className="w-4 h-4" />
                  ) : (
                    <Icon className="w-4 h-4" />
                  )}
                </div>
                <span
                  className={`text-[11px] font-semibold text-center leading-tight ${
                    isActive ? 'text-[#0A6ED1]' : isDone ? 'text-[#0F2747]' : 'text-[#5F7187]'
                  }`}
                >
                  {st.label}
                </span>
              </button>
            );
          })}
        </div>
      </div>

      {/* Feedback Banners */}
      {errorBanner && (
        <div className="p-3 rounded-xl border border-red-200 bg-red-50 text-xs text-red-800 flex items-start gap-2">
          <AlertCircle className="w-4 h-4 shrink-0 mt-0.5 text-red-600" />
          <span className="break-words flex-1">{errorBanner}</span>
        </div>
      )}
      {infoBanner && (
        <div className="p-3 rounded-xl border border-emerald-200 bg-emerald-50 text-xs text-emerald-800 flex items-start gap-2">
          <CheckCircle2 className="w-4 h-4 shrink-0 mt-0.5 text-emerald-600" />
          <span className="flex-1">{infoBanner}</span>
        </div>
      )}

      {/* Main Step Card */}
      <div className="bg-white border border-[#D9E4F0] rounded-2xl p-5 sm:p-6 shadow-2xs space-y-5">
        {/* ==================== STEP 1: REQUIREMENT ==================== */}
        {step === 0 && (
          <div className="space-y-5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-sm font-bold text-[#0F2747]">Describe your analytical requirement</h3>
              <div className="flex items-center gap-1 bg-[#F4F8FC] p-1 rounded-xl border border-[#D9E4F0]">
                <button
                  type="button"
                  onClick={() => setInputMode('TEXT')}
                  className={`px-3 py-1 rounded-lg text-xs font-semibold transition ${
                    inputMode === 'TEXT' ? 'bg-white text-[#0A6ED1] shadow-2xs' : 'text-[#5F7187]'
                  }`}
                >
                  Text
                </button>
                <button
                  type="button"
                  onClick={() => setInputMode('FILE')}
                  className={`px-3 py-1 rounded-lg text-xs font-semibold inline-flex items-center gap-1 transition ${
                    inputMode === 'FILE' ? 'bg-white text-[#0A6ED1] shadow-2xs' : 'text-[#5F7187]'
                  }`}
                >
                  <FileSpreadsheet className="w-3.5 h-3.5" /> Excel / CSV
                </button>
              </div>
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
              <div className="sm:col-span-2">
                <label className="block text-[11px] font-semibold text-[#5F7187] mb-1">
                  Business Domains
                </label>
                <input
                  type="text"
                  value={domainsInput}
                  onChange={(e) => setDomainsInput(e.target.value)}
                  placeholder="Sales, Finance"
                  className="w-full rounded-xl border border-[#D9E4F0] bg-[#F4F8FC] px-3 py-2 text-xs text-[#172B4D] outline-none focus:border-[#0A6ED1]"
                />
              </div>
              <div>
                <label className="block text-[11px] font-semibold text-[#5F7187] mb-1">
                  Target S/4HANA Release
                </label>
                <select
                  value={sapRelease}
                  onChange={(e) => setSapRelease(e.target.value as '2023' | '2025')}
                  className="w-full rounded-xl border border-[#D9E4F0] bg-[#F4F8FC] px-3 py-2 text-xs text-[#172B4D] outline-none focus:border-[#0A6ED1]"
                >
                  <option value="2023">S/4HANA 2023</option>
                  <option value="2025">S/4HANA 2025</option>
                </select>
              </div>
            </div>

            {inputMode === 'TEXT' ? (
              <div className="space-y-3">
                <textarea
                  rows={5}
                  value={reqText}
                  onChange={(e) => setReqText(e.target.value)}
                  placeholder="Example: Sales analytics cube with revenue, cost, gross margin %, average invoice value, distinct customers, YoY growth, by sales org, customer, product, and fiscal period..."
                  className="w-full rounded-xl border border-[#D9E4F0] bg-[#F4F8FC] p-3.5 text-xs text-[#172B4D] outline-none focus:border-[#0A6ED1]"
                />
                <div className="flex justify-end">
                  <button
                    type="button"
                    disabled={isAnalyzingReq || !reqText.trim()}
                    onClick={() => void handleAnalyzeText()}
                    className="px-5 py-2.5 rounded-xl bg-[#0A6ED1] hover:bg-[#1677FF] disabled:opacity-50 text-white text-xs font-semibold inline-flex items-center gap-2 shadow-xs transition"
                  >
                    {isAnalyzingReq ? (
                      <Loader2 className="w-4 h-4 animate-spin" />
                    ) : (
                      <Sparkles className="w-4 h-4" />
                    )}
                    {isAnalyzingReq ? 'Analyzing & Discovering...' : 'Analyze & Find Views'}
                    <ArrowRight className="w-3.5 h-3.5" />
                  </button>
                </div>
              </div>
            ) : (
              <div>
                <input
                  ref={fileInputRef}
                  type="file"
                  accept=".xlsx,.csv"
                  className="hidden"
                  onChange={(e) => void handleUploadFile(e.target.files?.[0] || null)}
                />
                <div
                  onClick={() => fileInputRef.current?.click()}
                  className="cursor-pointer border-2 border-dashed border-[#D9E4F0] hover:border-[#0A6ED1]/60 rounded-2xl p-10 text-center bg-[#F4F8FC]/60 transition"
                >
                  <Upload className="w-6 h-6 mx-auto text-[#0A6ED1] mb-2" />
                  <p className="text-xs font-bold text-[#0F2747]">
                    Click to upload .xlsx or .csv requirements file
                  </p>
                  {uploadedFileName && (
                    <p className="text-[11px] font-mono text-[#00A878] mt-1">{uploadedFileName}</p>
                  )}
                  {isAnalyzingReq && (
                    <div className="mt-3 inline-flex items-center gap-2 text-xs text-[#0A6ED1] font-semibold">
                      <Loader2 className="w-4 h-4 animate-spin" /> Parsing &amp; discovering views...
                    </div>
                  )}
                </div>
              </div>
            )}

            {reqAnalysis && (
              <div className="rounded-xl border border-[#D9E4F0] bg-[#F4F8FC] p-3.5 space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-semibold text-[#0F2747]">Last Analysis:</span>
                    <span className="px-2 py-0.5 rounded-full bg-white border border-[#D9E4F0] text-[11px]">
                      Domain: <strong>{reqAnalysis.domain || 'General'}</strong>
                    </span>
                    <span className="px-2 py-0.5 rounded-full bg-white border border-[#D9E4F0] text-[11px]">
                      Fields: <strong>{reqAnalysis.required_fields.length}</strong>
                    </span>
                    <button
                      type="button"
                      onClick={() => setShowReqFields((v) => !v)}
                      className="text-[#0A6ED1] hover:underline inline-flex items-center gap-0.5 text-[11px] font-medium"
                    >
                      {showReqFields ? 'Hide fields' : 'Preview fields'}
                      {showReqFields ? <ChevronUp className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />}
                    </button>
                  </div>
                  <button
                    type="button"
                    onClick={() => setStep(1)}
                    className="px-3 py-1 rounded-lg bg-[#00A878] text-white text-[11px] font-semibold inline-flex items-center gap-1"
                  >
                    Continue <ArrowRight className="w-3 h-3" />
                  </button>
                </div>
                {showReqFields && (
                  <div className="flex flex-wrap gap-1.5 pt-1">
                    {reqAnalysis.required_fields.map((rf, i) => (
                      <span
                        key={`${rf.name}-${i}`}
                        className={`text-[10px] font-mono px-2 py-0.5 rounded border ${
                          rf.classification?.toLowerCase().includes('calculated')
                            ? 'bg-purple-50 text-purple-800 border-purple-200'
                            : 'bg-white text-[#0F2747] border-[#D9E4F0]'
                        }`}
                      >
                        {rf.name}
                      </span>
                    ))}
                  </div>
                )}
              </div>
            )}
          </div>
        )}

        {/* ==================== STEP 2: DISCOVER VIEWS ==================== */}
        {step === 1 && (
          <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-sm font-bold text-[#0F2747]">Select BASIC CDS Views for AI Planning</h3>
                <p className="text-[11px] text-[#5F7187]">
                  Real metadata from the selected views will be sent to the LLM to design joins, logic, and KPI formulas.
                </p>
              </div>
              {reqAnalysis && (
                <button
                  type="button"
                  disabled={isAutoDiscovering}
                  onClick={() => void runAutoDiscovery(reqAnalysis, reqText, true)}
                  className="px-3 py-1.5 rounded-lg border border-[#D9E4F0] bg-white hover:bg-[#F4F8FC] text-xs font-semibold text-[#0F2747] inline-flex items-center gap-1.5"
                >
                  {isAutoDiscovering ? (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  ) : (
                    <RefreshCw className="w-3.5 h-3.5" />
                  )}
                  Re-run Discovery
                </button>
              )}
            </div>

            {isAutoDiscovering && (
              <div className="p-4 rounded-xl bg-blue-50 border border-blue-200 text-xs text-blue-900 flex items-center gap-2.5">
                <Loader2 className="w-4 h-4 animate-spin text-[#0A6ED1]" />
                <span>{autoDiscoveryStage || 'Discovering matching SAP CDS views...'}</span>
              </div>
            )}

            {autoDiscoverySummary && !isAutoDiscovering && (
              <div className="p-3 rounded-xl bg-emerald-50 border border-emerald-200 text-xs text-emerald-900 flex items-center gap-2">
                <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0" />
                <span>{autoDiscoverySummary}</span>
              </div>
            )}

            {/* Candidate Groups Grid */}
            {discoveredGroups.length > 0 && (
              <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
                {discoveredGroups.map((grp, gIdx) => {
                  const isActive = activeGroupId === grp.group_id;
                  const readyCount = grp.views.filter((v) =>
                    Boolean(resolvedMetaByView[v.toUpperCase()]?.metadata?.fields?.length)
                  ).length;
                  return (
                    <div
                      key={grp.group_id}
                      className={`p-3.5 rounded-xl border text-xs space-y-2 transition ${
                        isActive
                          ? 'bg-blue-50/70 border-[#0A6ED1] shadow-xs'
                          : 'bg-white border-[#D9E4F0] hover:border-[#0A6ED1]/50'
                      }`}
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0">
                          <div className="flex items-center gap-1 flex-wrap">
                            {gIdx === 0 && (
                              <span className="text-[9px] font-bold uppercase px-1.5 py-0.5 rounded bg-emerald-100 text-emerald-800">
                                Best
                              </span>
                            )}
                            {grp.is_set_cover && (
                              <span className="text-[9px] font-bold uppercase px-1.5 py-0.5 rounded bg-indigo-100 text-indigo-800">
                                Max Coverage
                              </span>
                            )}
                            <span className="text-[9px] font-mono px-1.5 py-0.5 rounded bg-[#F4F8FC] text-[#5F7187]">
                              {grp.group_type}
                            </span>
                          </div>
                          <div className="font-mono font-bold text-[#0F2747] mt-1 text-[11px] break-words">
                            {grp.label}
                          </div>
                        </div>
                        <div className="text-right shrink-0">
                          <div className="font-mono font-bold text-[#0A6ED1] text-sm">
                            {grp.coverage_pct.toFixed(0)}%
                          </div>
                        </div>
                      </div>
                      <div className="text-[11px] text-[#5F7187] space-y-1">
                        <div>
                          Matched <strong className="text-[#0F2747]">{grp.matched_count}</strong> •
                          Base gaps <strong className="text-[#0F2747]">{grp.missing_base_fields.length}</strong> •
                          Meta <strong className="text-[#0F2747]">{readyCount}/{grp.views.length}</strong>
                        </div>
                        {grp.kpi_count > 0 && (
                          <div className="text-[10px] text-purple-700 font-medium">
                            KPIs: {grp.computable_kpi_count}/{grp.kpi_count} operands ready (LLM plans formulas)
                          </div>
                        )}
                      </div>
                      <div className="flex items-center gap-2 pt-0.5">
                        <button
                          type="button"
                          onClick={() => {
                            setActiveGroupId(grp.group_id);
                            setSelectedViewNames(grp.views);
                            for (const vn of grp.views) {
                              const k = vn.toUpperCase();
                              if (!resolvedMetaByView[k]?.metadata?.fields?.length && !metaLoadingByView[k]) {
                                void loadMetadataForView(vn);
                              }
                            }
                          }}
                          className={`flex-1 py-1.5 rounded-lg text-[11px] font-semibold transition ${
                            isActive
                              ? 'bg-[#0A6ED1] text-white'
                              : 'bg-[#F4F8FC] hover:bg-blue-50 text-[#0A6ED1] border border-[#D9E4F0]'
                          }`}
                        >
                          {isActive ? 'Selected' : 'Use Group'}
                        </button>
                        <button
                          type="button"
                          onClick={() =>
                            setExpandedGroupId((prev) => (prev === grp.group_id ? null : grp.group_id))
                          }
                          className="px-2.5 py-1.5 rounded-lg text-[11px] font-semibold border border-[#D9E4F0] bg-white hover:bg-[#F4F8FC] text-[#0F2747]"
                        >
                          {expandedGroupId === grp.group_id ? 'Hide' : 'Fields'}
                        </button>
                      </div>
                    </div>
                  );
                })}
              </div>
            )}

            {/* Expanded Per-View Breakdown */}
            {expandedGroupId && (() => {
              const g = discoveredGroups.find((x) => x.group_id === expandedGroupId);
              if (!g) return null;
              return (
                <div className="p-4 rounded-xl border border-indigo-200 bg-indigo-50/30 space-y-3 text-xs">
                  <div className="flex items-center justify-between">
                    <span className="font-mono font-bold text-[#0F2747]">{g.label}</span>
                    <button
                      type="button"
                      onClick={() => setExpandedGroupId(null)}
                      className="text-[11px] text-[#5F7187] hover:text-[#0F2747]"
                    >
                      Close
                    </button>
                  </div>
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5">
                    {g.views.map((vn) => {
                      const rows = g.fields_by_view[vn] || [];
                      return (
                        <div key={vn} className="rounded-lg bg-white border border-[#D9E4F0] p-2.5">
                          <div className="flex items-center justify-between mb-1.5">
                            <span className="font-mono font-bold text-[#0F2747]">{vn}</span>
                            <span className="text-[10px] text-[#0A6ED1] font-semibold">{rows.length} fields</span>
                          </div>
                          {rows.length === 0 ? (
                            <p className="text-[10px] text-[#5F7187] italic">Join / bridge view</p>
                          ) : (
                            <div className="flex flex-wrap gap-1">
                              {rows.map((r, i) => (
                                <span
                                  key={`${r.business_field}-${i}`}
                                  className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-[#F4F8FC] border border-[#D9E4F0] text-[#0F2747]"
                                  title={`${r.business_field} → ${r.actual_field}`}
                                >
                                  {r.actual_field}
                                </span>
                              ))}
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                  {g.missing_base_fields.length > 0 && (
                    <div className="text-[11px] text-amber-800">
                      <strong>Unmatched base fields:</strong> {g.missing_base_fields.join(', ')}
                    </div>
                  )}
                </div>
              );
            })()}

            {/* Individual View Checklist */}
            {allCandidates.length > 0 && (
              <div className="border border-[#D9E4F0] rounded-xl overflow-hidden">
                <div className="bg-[#F4F8FC] px-3.5 py-2 border-b border-[#D9E4F0] text-[10px] font-bold uppercase text-[#5F7187] flex items-center justify-between">
                  <span>Selected CDS Views ({selectedViewNames.length})</span>
                  <span>{selectedViewsWithMeta.length} with metadata ready</span>
                </div>
                <div className="divide-y divide-[#D9E4F0] max-h-60 overflow-y-auto">
                  {allCandidates.map((cand) => {
                    const key = cand.view_name.toUpperCase();
                    const checked = selectedViewNames.includes(cand.view_name);
                    const resolved = resolvedMetaByView[key];
                    const loading = Boolean(metaLoadingByView[key]);
                    const err = metaErrorByView[key];
                    return (
                      <div
                        key={cand.view_name}
                        className="px-3.5 py-2 flex items-center justify-between gap-2 text-xs hover:bg-[#F4F8FC]/60"
                      >
                        <label className="flex items-center gap-2.5 cursor-pointer min-w-0">
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={() => toggleViewSelection(cand.view_name)}
                            className="rounded border-[#D9E4F0]"
                          />
                          <div className="min-w-0">
                            <span className="font-mono font-bold text-[#0F2747]">{cand.view_name}</span>
                            {cand.description && (
                              <span className="text-[11px] text-[#5F7187] ml-2 truncate">
                                {cand.description}
                              </span>
                            )}
                          </div>
                        </label>
                        <div className="flex items-center gap-2 shrink-0">
                          {loading ? (
                            <span className="text-[10px] text-[#0A6ED1] inline-flex items-center gap-1">
                              <Loader2 className="w-3 h-3 animate-spin" /> Loading
                            </span>
                          ) : resolved ? (
                            <span className="text-[10px] font-mono px-2 py-0.5 rounded bg-emerald-50 text-emerald-700 border border-emerald-200">
                              {resolved.field_count} fields
                            </span>
                          ) : err ? (
                            <span className="text-[10px] text-red-600">Unavailable</span>
                          ) : (
                            <button
                              type="button"
                              onClick={() => void loadMetadataForView(cand.view_name)}
                              className="text-[10px] font-semibold text-[#0A6ED1] hover:underline"
                            >
                              Load meta
                            </button>
                          )}
                        </div>
                      </div>
                    );
                  })}
                </div>
              </div>
            )}

            {/* Optional target names & CTA */}
            <div className="space-y-2.5 pt-2 border-t border-[#D9E4F0]">
              {selectedViewsWithMeta.length > 0 && (
                <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                  <span className="font-semibold text-[#5F7187]">
                    Sending to LLM ({selectedViewsWithMeta.length}):
                  </span>
                  {selectedViewsWithMeta.map((v) => (
                    <span
                      key={v.view_name}
                      className="font-mono text-[10px] px-2 py-0.5 rounded-full bg-blue-50 text-[#0A6ED1] border border-blue-200"
                    >
                      {v.view_name} ({(v.fields || []).length}f)
                    </span>
                  ))}
                </div>
              )}
              <div className="flex flex-wrap items-end justify-between gap-3">
              <div className="flex flex-wrap gap-2.5">
                <div>
                  <label className="block text-[10px] font-semibold text-[#5F7187] mb-1">
                    Cube Name (optional)
                  </label>
                  <input
                    type="text"
                    value={desiredCubeName}
                    onChange={(e) => setDesiredCubeName(e.target.value)}
                    placeholder="ZI_SALES_CUBE"
                    className="rounded-lg border border-[#D9E4F0] bg-[#F4F8FC] px-2.5 py-1.5 text-xs font-mono w-44"
                  />
                </div>
                <div>
                  <label className="block text-[10px] font-semibold text-[#5F7187] mb-1">
                    Query Name (optional)
                  </label>
                  <input
                    type="text"
                    value={desiredQueryName}
                    onChange={(e) => setDesiredQueryName(e.target.value)}
                    placeholder="ZC_SALES_Q"
                    className="rounded-lg border border-[#D9E4F0] bg-[#F4F8FC] px-2.5 py-1.5 text-xs font-mono w-44"
                  />
                </div>
              </div>
              <button
                type="button"
                disabled={
                  isGeneratingPlan ||
                  selectedViewsWithMeta.length === 0 ||
                  missingMetadataViews.length > 0
                }
                onClick={() => void handleGenerateAIPlan(false)}
                className="px-5 py-2.5 rounded-xl bg-[#0A6ED1] hover:bg-[#1677FF] disabled:opacity-50 text-white text-xs font-semibold inline-flex items-center gap-2 shadow-xs transition"
              >
                {isGeneratingPlan ? (
                  <Loader2 className="w-4 h-4 animate-spin" />
                ) : (
                  <Sparkles className="w-4 h-4" />
                )}
                {isGeneratingPlan ? 'LLM Designing Plan...' : 'Generate AI Plan & Logic'}
                <ArrowRight className="w-3.5 h-3.5" />
              </button>
              </div>
            </div>
          </div>
        )}

        {/* ==================== STEP 3: AI PLAN & VERIFY ==================== */}
        {step === 2 && (
          <div className="space-y-5">
            {!llmPlan ? (
              <div className="p-10 text-center space-y-3 text-xs text-[#5F7187]">
                <Sparkles className="w-7 h-7 mx-auto text-[#0A6ED1]" />
                <p>No AI plan generated yet. Select views in Step 2 and click Generate AI Plan &amp; Logic.</p>
                <button
                  type="button"
                  onClick={() => setStep(1)}
                  className="px-4 py-2 rounded-xl bg-[#0A6ED1] text-white font-semibold"
                >
                  Go to Discover Views
                </button>
              </div>
            ) : (
              <>
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="space-y-1">
                    <div className="flex items-center gap-2 flex-wrap">
                      <h3 className="text-sm font-bold text-[#0F2747]">Verify AI Architecture &amp; Formulas</h3>
                      {llmPlan.model_used && (
                        <span className="text-[10px] font-mono px-2 py-0.5 rounded-full bg-purple-50 text-purple-700 border border-purple-200">
                          {llmPlan.model_used}
                        </span>
                      )}
                      <span className="text-[10px] font-mono px-2 py-0.5 rounded-full bg-blue-50 text-[#0A6ED1] border border-blue-200">
                        {llmPlan.integration_strategy || 'MULTI_VIEW'}
                      </span>
                      {Array.isArray(llmPlan.selected_views_sent_to_llm) && (
                        <span
                          className={`text-[10px] font-mono px-2 py-0.5 rounded-full border ${
                            (llmPlan.views_omitted_by_llm || []).length === 0
                              ? 'bg-emerald-50 text-emerald-700 border-emerald-200'
                              : 'bg-amber-50 text-amber-800 border-amber-300'
                          }`}
                        >
                          Using {(llmPlan.views_used_by_llm || []).length}/{llmPlan.selected_views_sent_to_llm.length} selected views
                        </span>
                      )}
                    </div>
                    <p className="text-xs text-[#5F7187]">{llmPlan.architecture_summary}</p>
                    {(llmPlan.views_omitted_by_llm || []).length > 0 && (
                      <div className="mt-1.5 flex flex-wrap items-center gap-2 text-[11px] text-amber-900 bg-amber-50 border border-amber-200 rounded-lg px-2.5 py-1.5">
                        <span>
                          Omitted by LLM: <strong className="font-mono">{llmPlan.views_omitted_by_llm.join(', ')}</strong>
                        </span>
                        <button
                          type="button"
                          disabled={isGeneratingPlan}
                          onClick={() =>
                            void handleGenerateAIPlan(
                              true,
                              `Include ALL selected CDS views in source_views and connect them via joins or associations: ${llmPlan.selected_views_sent_to_llm.join(', ')}. Specifically integrate: ${llmPlan.views_omitted_by_llm.join(', ')}.`
                            )
                          }
                          className="text-[10px] font-bold px-2 py-0.5 rounded bg-amber-600 hover:bg-amber-700 text-white"
                        >
                          Include All Views
                        </button>
                      </div>
                    )}
                  </div>
                  <div className="text-right text-[11px] font-mono text-[#0F2747]">
                    <div>Grain: <strong>{llmPlan.cube_grain || '—'}</strong></div>
                  </div>
                </div>

                {/* Graphical Architecture Flow Diagram */}
                <div className="p-4 rounded-2xl bg-[#F4F8FC] border border-[#D9E4F0]">
                  <div className="grid grid-cols-1 md:grid-cols-[1fr_auto_1fr_auto_1fr] items-center gap-3">
                    {/* Source Views */}
                    <div className="p-3 rounded-xl bg-white border border-[#D9E4F0] space-y-1.5">
                      <div className="text-[10px] font-bold uppercase text-[#5F7187] flex items-center gap-1">
                        <Database className="w-3 h-3 text-[#0A6ED1]" /> Source Views
                      </div>
                      {(llmPlan.source_views || []).map((sv: any, i: number) => {
                        const notUsed = sv.included_by_llm === false || sv.role === 'NOT_USED_BY_LLM';
                        return (
                          <div
                            key={i}
                            className={`space-y-0.5 rounded px-1.5 py-1 ${
                              notUsed ? 'bg-amber-50 border border-amber-200' : ''
                            }`}
                            title={sv.rationale || ''}
                          >
                            <div className="flex items-center justify-between gap-2 text-[11px]">
                              <span className="font-mono font-bold text-[#0F2747] truncate">
                                {sv.cds_view_name}
                              </span>
                              <span
                                className={`text-[9px] px-1.5 py-0.5 rounded shrink-0 font-semibold ${
                                  notUsed
                                    ? 'bg-amber-200 text-amber-900'
                                    : 'bg-[#F4F8FC] text-[#5F7187]'
                                }`}
                              >
                                {notUsed ? 'NOT USED' : sv.role}
                              </span>
                            </div>
                          </div>
                        );
                      })}
                    </div>

                    <ArrowRight className="w-5 h-5 text-[#0A6ED1] mx-auto rotate-90 md:rotate-0" />

                    {/* Cube Layer */}
                    <div className="p-3 rounded-xl bg-indigo-50/70 border border-indigo-200 space-y-1.5 text-center">
                      <div className="text-[10px] font-bold uppercase text-indigo-700 flex items-center justify-center gap-1">
                        <Layers className="w-3 h-3" /> Cube Layer
                      </div>
                      <div className="font-mono font-bold text-xs text-[#0F2747]">{cubeName}</div>
                      <div className="text-[10px] text-indigo-800">
                        {(llmPlan.dimensions || []).length} dims • {(llmPlan.measures || []).length} measures •{' '}
                        {(llmPlan.joins || []).length} joins
                      </div>
                    </div>

                    <ArrowRight className="w-5 h-5 text-[#0A6ED1] mx-auto rotate-90 md:rotate-0" />

                    {/* Analytical Query Layer */}
                    <div className="p-3 rounded-xl bg-emerald-50/70 border border-emerald-200 space-y-1.5 text-center">
                      <div className="text-[10px] font-bold uppercase text-emerald-700 flex items-center justify-center gap-1">
                        <Sparkles className="w-3 h-3" /> Analytical Query
                      </div>
                      <div className="font-mono font-bold text-xs text-[#0F2747]">{queryName}</div>
                      <div className="text-[10px] text-emerald-800">
                        {(llmPlan.calculated_kpis || []).length} KPI formula(s) •{' '}
                        {(llmPlan.parameters || []).length} param(s)
                      </div>
                    </div>
                  </div>
                </div>

                {/* Joins & Associations */}
                {((llmPlan.joins || []).length > 0 || (llmPlan.associations || []).length > 0) && (
                  <div className="space-y-2">
                    <h4 className="text-xs font-bold uppercase text-[#5F7187] flex items-center gap-1.5">
                      <GitBranch className="w-3.5 h-3.5" /> Joins &amp; Associations
                    </h4>
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-2.5 text-xs">
                      {(llmPlan.joins || []).map((j: any, i: number) => (
                        <div key={`j-${i}`} className="p-3 rounded-xl border border-[#D9E4F0] bg-white space-y-1">
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-mono font-bold text-[#0F2747]">
                              {j.left_view} → {j.right_view}
                            </span>
                            <span className="text-[9px] font-bold px-1.5 py-0.5 rounded bg-blue-50 text-[#0A6ED1]">
                              {j.join_type}
                            </span>
                          </div>
                          <div className="font-mono text-[10px] text-[#0A6ED1]">ON {j.on_condition}</div>
                          {j.rationale && <div className="text-[10px] text-[#5F7187]">{j.rationale}</div>}
                        </div>
                      ))}
                      {(llmPlan.associations || []).map((a: any, i: number) => (
                        <div key={`a-${i}`} className="p-3 rounded-xl border border-[#D9E4F0] bg-white space-y-1">
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-mono font-bold text-[#0F2747]">
                              {a.name} → {a.target_view}
                            </span>
                            <span className="text-[9px] font-mono px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700">
                              [{a.cardinality}]
                            </span>
                          </div>
                          <div className="font-mono text-[10px] text-indigo-700">ON {a.on_condition}</div>
                          {a.rationale && <div className="text-[10px] text-[#5F7187]">{a.rationale}</div>}
                        </div>
                      ))}
                    </div>
                  </div>
                )}

                {/* Calculated KPIs & Formulas */}
                {(llmPlan.calculated_kpis || []).length > 0 && (
                  <div className="space-y-2">
                    <h4 className="text-xs font-bold uppercase text-purple-800">
                      Calculated KPIs &amp; Logics ({llmPlan.calculated_kpis.length})
                    </h4>
                    <div className="overflow-x-auto border border-purple-200 rounded-xl">
                      <table className="w-full text-left border-collapse text-xs">
                        <thead>
                          <tr className="bg-purple-50 border-b border-purple-200 text-[10px] font-bold uppercase text-purple-800">
                            <th className="py-2 px-3">KPI</th>
                            <th className="py-2 px-3">Layer</th>
                            <th className="py-2 px-3">Business Logic</th>
                            <th className="py-2 px-3">ABAP CDS Expression</th>
                          </tr>
                        </thead>
                        <tbody className="divide-y divide-[#D9E4F0] bg-white">
                          {llmPlan.calculated_kpis.map((k: any, i: number) => (
                            <tr key={i}>
                              <td className="py-2 px-3">
                                <div className="font-mono font-bold text-[#0F2747]">{k.alias}</div>
                                <div className="text-[10px] text-[#5F7187]">{k.label}</div>
                              </td>
                              <td className="py-2 px-3">
                                <span className="text-[9px] font-bold font-mono px-2 py-0.5 rounded bg-indigo-50 text-indigo-700 border border-indigo-200">
                                  {k.layer || 'QUERY'}
                                </span>
                              </td>
                              <td className="py-2 px-3 text-[11px] text-[#172B4D]">{k.business_logic}</td>
                              <td className="py-2 px-3 font-mono text-[10px] text-purple-900">
                                {k.abap_cds_expression}
                              </td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  </div>
                )}

                {/* Dimensions & Measures Compact Side-by-Side */}
                <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
                  <div className="border border-[#D9E4F0] rounded-xl overflow-hidden">
                    <div className="bg-[#F4F8FC] px-3 py-2 border-b border-[#D9E4F0] text-[10px] font-bold uppercase text-[#5F7187]">
                      Dimensions &amp; Keys ({(llmPlan.dimensions || []).length})
                    </div>
                    <div className="max-h-56 overflow-y-auto divide-y divide-[#D9E4F0] text-[11px]">
                      {(llmPlan.dimensions || []).map((d: any, i: number) => (
                        <div key={i} className="px-3 py-1.5 flex items-center justify-between gap-2">
                          <div>
                            <span className="font-mono font-semibold text-[#0F2747]">{d.alias}</span>
                            {d.is_key && (
                              <span className="ml-1.5 text-[9px] font-mono px-1 rounded bg-amber-50 text-amber-800 border border-amber-200">
                                KEY
                              </span>
                            )}
                          </div>
                          <span className="font-mono text-[10px] text-[#5F7187] truncate">
                            {d.source_view}.{d.source_field}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>

                  <div className="border border-[#D9E4F0] rounded-xl overflow-hidden">
                    <div className="bg-[#F4F8FC] px-3 py-2 border-b border-[#D9E4F0] text-[10px] font-bold uppercase text-[#5F7187]">
                      Base Measures ({(llmPlan.measures || []).length})
                    </div>
                    <div className="max-h-56 overflow-y-auto divide-y divide-[#D9E4F0] text-[11px]">
                      {(llmPlan.measures || []).map((m: any, i: number) => (
                        <div key={i} className="px-3 py-1.5 flex items-center justify-between gap-2">
                          <div>
                            <span className="font-mono font-semibold text-[#0F2747]">{m.alias}</span>
                            <span className="ml-1.5 text-[9px] font-mono px-1 rounded bg-emerald-50 text-emerald-700 border border-emerald-200">
                              {m.aggregation || '#SUM'}
                            </span>
                          </div>
                          <span className="font-mono text-[10px] text-[#5F7187] truncate">
                            {m.source_view}.{m.source_field}
                            {m.currency_ref ? ` (${m.currency_ref})` : m.unit_ref ? ` (${m.unit_ref})` : ''}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                </div>

                {/* Parameters, Filters & Notes */}
                {((llmPlan.parameters || []).length > 0 || (llmPlan.notes || []).length > 0) && (
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-[11px]">
                    {(llmPlan.parameters || []).length > 0 && (
                      <div className="p-3 rounded-xl bg-[#F4F8FC] border border-[#D9E4F0] space-y-1">
                        <div className="text-[10px] font-bold uppercase text-[#5F7187]">Parameters</div>
                        {llmPlan.parameters.map((p: any, i: number) => (
                          <div key={i} className="font-mono text-[#0F2747]">
                            <strong>{p.name}</strong> : {p.data_type} — <span className="font-sans text-[#5F7187]">{p.purpose}</span>
                          </div>
                        ))}
                      </div>
                    )}
                    {(llmPlan.notes || []).length > 0 && (
                      <div className="p-3 rounded-xl bg-amber-50/70 border border-amber-200 space-y-1 text-amber-900">
                        <div className="text-[10px] font-bold uppercase">Architect Notes</div>
                        {llmPlan.notes.map((n: string, i: number) => (
                          <div key={i}>• {n}</div>
                        ))}
                      </div>
                    )}
                  </div>
                )}

                {/* Refine Plan + Approve CTA */}
                <div className="pt-3 border-t border-[#D9E4F0] flex flex-col sm:flex-row gap-2.5 items-stretch sm:items-center">
                  <input
                    type="text"
                    value={planFeedback}
                    onChange={(e) => setPlanFeedback(e.target.value)}
                    placeholder="Refine plan (e.g., change join to association, add FiscalYear parameter, adjust KPI formula)..."
                    className="flex-1 rounded-xl border border-[#D9E4F0] bg-[#F4F8FC] px-3 py-2 text-xs outline-none focus:border-[#0A6ED1]"
                  />
                  <button
                    type="button"
                    disabled={isGeneratingPlan || !planFeedback.trim()}
                    onClick={() => void handleGenerateAIPlan(true)}
                    className="px-4 py-2 rounded-xl border border-[#D9E4F0] bg-white hover:bg-[#F4F8FC] disabled:opacity-50 text-xs font-semibold text-[#0F2747] inline-flex items-center justify-center gap-1.5"
                  >
                    {isGeneratingPlan ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />}
                    Refine Plan
                  </button>
                  <button
                    type="button"
                    disabled={isGeneratingCode}
                    onClick={() => void handleGenerateCode()}
                    className="px-5 py-2 rounded-xl bg-[#00A878] hover:bg-[#00A878]/90 disabled:opacity-50 text-white text-xs font-bold inline-flex items-center justify-center gap-2 shadow-xs transition whitespace-nowrap"
                  >
                    {isGeneratingCode ? <Loader2 className="w-4 h-4 animate-spin" /> : <Code2 className="w-4 h-4" />}
                    {isGeneratingCode ? 'Generating ABAP CDS...' : 'Approve Plan & Generate Code'}
                  </button>
                </div>
              </>
            )}
          </div>
        )}

        {/* ==================== STEP 4: CODE & VALIDATE ==================== */}
        {step === 3 && (
          <div className="space-y-4">
            {!cubeDDL && !queryDDL ? (
              <div className="p-10 text-center space-y-3 text-xs text-[#5F7187]">
                <Code2 className="w-7 h-7 mx-auto text-[#0A6ED1]" />
                <p>Approve the AI Plan in Step 3 to generate Cube and Analytical Query ABAP CDS code.</p>
                <button
                  type="button"
                  onClick={() => setStep(2)}
                  className="px-4 py-2 rounded-xl bg-[#0A6ED1] text-white font-semibold"
                >
                  Go to AI Plan
                </button>
              </div>
            ) : (
              <>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2 flex-wrap">
                    <h3 className="text-sm font-bold text-[#0F2747]">Generated ABAP CDS View Entities</h3>
                    {codeValidation && (
                      <span
                        className={`text-[10px] font-bold font-mono px-2 py-0.5 rounded-full border inline-flex items-center gap-1 ${
                          codeValidation.valid
                            ? 'bg-emerald-50 text-emerald-700 border-emerald-300'
                            : 'bg-red-50 text-red-700 border-red-300'
                        }`}
                      >
                        {codeValidation.valid ? (
                          <CheckCircle2 className="w-3 h-3" />
                        ) : (
                          <XCircle className="w-3 h-3" />
                        )}
                        {codeValidation.valid ? 'SYNTAX VALID' : `${codeValidation.errors.length} ERROR(S)`}
                      </span>
                    )}
                    {codeModelUsed && (
                      <span className="text-[10px] font-mono px-2 py-0.5 rounded-full bg-purple-50 text-purple-700 border border-purple-200">
                        {codeModelUsed}
                      </span>
                    )}
                  </div>
                  <div className="flex items-center gap-1.5">
                    <button
                      type="button"
                      disabled={isValidatingCode}
                      onClick={() => void handleRevalidateCode()}
                      className="px-3 py-1.5 rounded-lg border border-[#D9E4F0] bg-white hover:bg-[#F4F8FC] text-xs font-semibold text-[#0F2747] inline-flex items-center gap-1"
                    >
                      {isValidatingCode ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <ShieldCheck className="w-3.5 h-3.5" />}
                      Re-validate
                    </button>
                    {codeValidation && !codeValidation.valid && (
                      <button
                        type="button"
                        disabled={isGeneratingCode}
                        onClick={() => void handleGenerateCode({ autoFix: true })}
                        className="px-3 py-1.5 rounded-lg bg-amber-500 hover:bg-amber-600 text-white text-xs font-semibold inline-flex items-center gap-1"
                      >
                        {isGeneratingCode ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Wand2 className="w-3.5 h-3.5" />}
                        Auto-Fix with LLM
                      </button>
                    )}
                  </div>
                </div>

                {/* Validation Messages */}
                {codeValidation && (codeValidation.errors.length > 0 || codeValidation.warnings.length > 0) && (
                  <div className="space-y-2">
                    {codeValidation.errors.length > 0 && (
                      <div className="p-3 rounded-xl bg-red-50 border border-red-200 text-xs text-red-800 space-y-1">
                        <div className="font-bold">Syntax / Grounding Errors</div>
                        {codeValidation.errors.map((e, i) => (
                          <div key={i}>• {e}</div>
                        ))}
                      </div>
                    )}
                    {codeValidation.warnings.length > 0 && (
                      <div className="p-3 rounded-xl bg-amber-50 border border-amber-200 text-xs text-amber-900 space-y-1">
                        <div className="font-bold flex items-center gap-1">
                          <AlertTriangle className="w-3.5 h-3.5" /> Notes ({codeValidation.warnings.length})
                        </div>
                        {codeValidation.warnings.map((w, i) => (
                          <div key={i}>• {w}</div>
                        ))}
                      </div>
                    )}
                  </div>
                )}

                {/* Code Tabs & Toolbar */}
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-1 bg-[#F4F8FC] p-1 rounded-xl border border-[#D9E4F0]">
                    <button
                      type="button"
                      onClick={() => setActiveCodeTab('CUBE')}
                      className={`px-3.5 py-1.5 rounded-lg text-xs font-semibold font-mono transition ${
                        activeCodeTab === 'CUBE' ? 'bg-white text-[#0A6ED1] shadow-2xs' : 'text-[#5F7187]'
                      }`}
                    >
                      CUBE: {cubeName}
                    </button>
                    <button
                      type="button"
                      onClick={() => setActiveCodeTab('QUERY')}
                      className={`px-3.5 py-1.5 rounded-lg text-xs font-semibold font-mono transition ${
                        activeCodeTab === 'QUERY' ? 'bg-white text-[#00A878] shadow-2xs' : 'text-[#5F7187]'
                      }`}
                    >
                      QUERY: {queryName}
                    </button>
                  </div>
                  <div className="flex items-center gap-1.5">
                    <button
                      type="button"
                      onClick={() => void handleCopy(activeCodeTab)}
                      className="px-3 py-1.5 rounded-lg border border-[#D9E4F0] bg-white hover:bg-[#F4F8FC] text-xs font-semibold text-[#0F2747] inline-flex items-center gap-1"
                    >
                      {copiedKey === activeCodeTab ? <Check className="w-3.5 h-3.5 text-[#00A878]" /> : <Copy className="w-3.5 h-3.5" />}
                      {copiedKey === activeCodeTab ? 'Copied' : 'Copy'}
                    </button>
                    <button
                      type="button"
                      onClick={() =>
                        downloadTextFile(
                          `${(activeCodeTab === 'CUBE' ? cubeName : queryName).toLowerCase()}.ddls`,
                          activeCodeTab === 'CUBE' ? cubeDDL : queryDDL
                        )
                      }
                      className="px-3 py-1.5 rounded-lg border border-[#D9E4F0] bg-white hover:bg-[#F4F8FC] text-xs font-semibold text-[#0F2747] inline-flex items-center gap-1"
                    >
                      <Download className="w-3.5 h-3.5" /> .ddls
                    </button>
                  </div>
                </div>

                {/* Editable ABAP CDS Code View */}
                <textarea
                  rows={22}
                  spellCheck={false}
                  value={activeCodeTab === 'CUBE' ? cubeDDL : queryDDL}
                  onChange={(e) =>
                    activeCodeTab === 'CUBE' ? setCubeDDL(e.target.value) : setQueryDDL(e.target.value)
                  }
                  className="w-full rounded-xl bg-[#0F172A] text-[#E2E8F0] font-mono text-[12px] leading-relaxed p-4 border border-[#1E293B] outline-none focus:border-[#0A6ED1]"
                />

                {codeExplanation && (
                  <p className="text-[11px] text-[#5F7187]">{codeExplanation}</p>
                )}

                {/* Refine Code + Next CTA */}
                <div className="pt-2 border-t border-[#D9E4F0] flex flex-col sm:flex-row gap-2.5 items-stretch sm:items-center">
                  <input
                    type="text"
                    value={codeFeedback}
                    onChange={(e) => setCodeFeedback(e.target.value)}
                    placeholder="Ask LLM to tweak syntax, annotations, aliases, or formulas..."
                    className="flex-1 rounded-xl border border-[#D9E4F0] bg-[#F4F8FC] px-3 py-2 text-xs outline-none focus:border-[#0A6ED1]"
                  />
                  <button
                    type="button"
                    disabled={isGeneratingCode || !codeFeedback.trim()}
                    onClick={() => void handleGenerateCode({ feedback: codeFeedback })}
                    className="px-4 py-2 rounded-xl border border-[#D9E4F0] bg-white hover:bg-[#F4F8FC] disabled:opacity-50 text-xs font-semibold text-[#0F2747] inline-flex items-center justify-center gap-1.5"
                  >
                    {isGeneratingCode ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <Sparkles className="w-3.5 h-3.5" />}
                    Update Code
                  </button>
                  <button
                    type="button"
                    onClick={() => setStep(4)}
                    className="px-5 py-2 rounded-xl bg-[#0A6ED1] hover:bg-[#1677FF] text-white text-xs font-bold inline-flex items-center justify-center gap-2 whitespace-nowrap"
                  >
                    Push to Eclipse (ADT) <ArrowRight className="w-3.5 h-3.5" />
                  </button>
                </div>
              </>
            )}
          </div>
        )}

        {/* ==================== STEP 5: PUSH TO ECLIPSE (ADT) ==================== */}
        {step === 4 && (
          <div className="space-y-5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-sm font-bold text-[#0F2747]">Push Cube &amp; Query to Eclipse via SAP ADT</h3>
                <p className="text-[11px] text-[#5F7187]">
                  Creates the Cube first, uploads &amp; verifies source, activates (optional), then repeats for the Analytical Query.
                </p>
              </div>
              <button
                type="button"
                disabled={isLoadingADT}
                onClick={() => void handleLoadADTStatus()}
                className="px-3 py-1.5 rounded-lg border border-[#D9E4F0] bg-white hover:bg-[#F4F8FC] text-xs font-semibold text-[#0F2747] inline-flex items-center gap-1.5"
              >
                {isLoadingADT ? <Loader2 className="w-3.5 h-3.5 animate-spin" /> : <RefreshCw className="w-3.5 h-3.5" />}
                Refresh ADT Status
              </button>
            </div>

            {/* ADT Readiness Banner */}
            {adtStatus && (
              <div
                className={`p-3.5 rounded-xl border text-xs flex items-start gap-2.5 ${
                  adtStatus.write_enabled
                    ? 'bg-emerald-50 border-emerald-200 text-emerald-900'
                    : 'bg-amber-50 border-amber-200 text-amber-900'
                }`}
              >
                {adtStatus.write_enabled ? (
                  <CheckCircle2 className="w-4 h-4 text-emerald-600 shrink-0 mt-0.5" />
                ) : (
                  <AlertTriangle className="w-4 h-4 text-amber-600 shrink-0 mt-0.5" />
                )}
                <div className="space-y-0.5">
                  <div className="font-bold">
                    {adtStatus.write_enabled
                      ? `SAP ADT Write Ready — ${adtStatus.sap_system_id} (Client ${adtStatus.sap_client})`
                      : 'SAP ADT Write Mode Unavailable'}
                  </div>
                  {adtStatus.reason && <div>{adtStatus.reason}</div>}
                </div>
              </div>
            )}

            {/* Target Config Grid */}
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 text-xs">
              <div>
                <label className="block text-[10px] font-bold uppercase text-[#5F7187] mb-1">Cube Name</label>
                <input
                  type="text"
                  value={cubeName}
                  onChange={(e) => syncCubeName(e.target.value.toUpperCase())}
                  className="w-full rounded-xl border border-[#D9E4F0] bg-[#F4F8FC] px-3 py-2 font-mono"
                />
              </div>
              <div>
                <label className="block text-[10px] font-bold uppercase text-[#5F7187] mb-1">Query Name</label>
                <input
                  type="text"
                  value={queryName}
                  onChange={(e) => syncQueryName(e.target.value.toUpperCase())}
                  className="w-full rounded-xl border border-[#D9E4F0] bg-[#F4F8FC] px-3 py-2 font-mono"
                />
              </div>
              <div>
                <label className="block text-[10px] font-bold uppercase text-[#5F7187] mb-1">SAP Package</label>
                <input
                  type="text"
                  value={sapPackage}
                  onChange={(e) => setSapPackage(e.target.value.toUpperCase())}
                  className="w-full rounded-xl border border-[#D9E4F0] bg-[#F4F8FC] px-3 py-2 font-mono"
                />
              </div>
              <div>
                <label className="block text-[10px] font-bold uppercase text-[#5F7187] mb-1">Transport Request</label>
                {adtStatus && adtStatus.eligible_transports.length > 0 ? (
                  <select
                    value={transportRequest}
                    onChange={(e) => setTransportRequest(e.target.value)}
                    className="w-full rounded-xl border border-[#D9E4F0] bg-[#F4F8FC] px-3 py-2 font-mono"
                  >
                    {adtStatus.eligible_transports.map((tr) => (
                      <option key={tr.number} value={tr.number}>
                        {tr.number} {tr.description ? `— ${tr.description}` : ''}
                      </option>
                    ))}
                  </select>
                ) : (
                  <input
                    type="text"
                    value={transportRequest}
                    onChange={(e) => setTransportRequest(e.target.value.toUpperCase())}
                    placeholder="S3XK911848"
                    className="w-full rounded-xl border border-[#D9E4F0] bg-[#F4F8FC] px-3 py-2 font-mono"
                  />
                )}
              </div>
            </div>

            <div className="space-y-2 text-xs text-[#0F2747]">
              <label className="flex items-center gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={activateOnPush}
                  onChange={(e) => setActivateOnPush(e.target.checked)}
                  className="rounded border-[#D9E4F0]"
                />
                Activate selected CDS objects immediately in SAP DEV after upload
              </label>
              <label className="flex items-center gap-2 cursor-pointer font-medium">
                <input
                  type="checkbox"
                  checked={pushConfirmed}
                  onChange={(e) => setPushConfirmed(e.target.checked)}
                  className="rounded border-[#D9E4F0]"
                />
                I reviewed the generated ABAP CDS code and confirm pushing the selected objects to SAP DEV.
              </label>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2.5 pt-2 border-t border-[#D9E4F0]">
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={!cubeDDL}
                  onClick={() => downloadTextFile(`${cubeName.toLowerCase()}.ddls`, cubeDDL)}
                  className="px-3 py-2 rounded-xl border border-[#D9E4F0] bg-white hover:bg-[#F4F8FC] disabled:opacity-50 text-xs font-semibold text-[#0F2747] inline-flex items-center gap-1.5"
                >
                  <Download className="w-3.5 h-3.5" /> Cube .ddls
                </button>
                <button
                  type="button"
                  disabled={!queryDDL}
                  onClick={() => downloadTextFile(`${queryName.toLowerCase()}.ddls`, queryDDL)}
                  className="px-3 py-2 rounded-xl border border-[#D9E4F0] bg-white hover:bg-[#F4F8FC] disabled:opacity-50 text-xs font-semibold text-[#0F2747] inline-flex items-center gap-1.5"
                >
                  <Download className="w-3.5 h-3.5" /> Query .ddls
                </button>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  disabled={
                    isPushing ||
                    !pushConfirmed ||
                    !cubeDDL ||
                    !transportRequest.trim() ||
                    !sapPackage.trim() ||
                    adtStatus?.write_enabled === false
                  }
                  onClick={() => void handlePushToADT('CUBE_ONLY')}
                  className="px-4 py-2.5 rounded-xl bg-[#0F2747] hover:bg-[#0F2747]/90 disabled:opacity-50 text-white text-xs font-bold inline-flex items-center gap-2 shadow-xs transition"
                >
                  {isPushing ? <Loader2 className="w-4 h-4 animate-spin" /> : <Upload className="w-4 h-4" />}
                  Push Cube Only
                </button>
                <button
                  type="button"
                  disabled={
                    isPushing ||
                    !pushConfirmed ||
                    !queryDDL ||
                    !transportRequest.trim() ||
                    !sapPackage.trim() ||
                    adtStatus?.write_enabled === false
                  }
                  onClick={() => void handlePushToADT('QUERY_ONLY')}
                  className="px-4 py-2.5 rounded-xl bg-[#1D4ED8] hover:bg-[#1D4ED8]/90 disabled:opacity-50 text-white text-xs font-bold inline-flex items-center gap-2 shadow-xs transition"
                >
                  {isPushing ? <Loader2 className="w-4 h-4 animate-spin" /> : <Upload className="w-4 h-4" />}
                  Push Query Only
                </button>
                <button
                  type="button"
                  disabled={
                    isPushing ||
                    !pushConfirmed ||
                    !cubeDDL ||
                    !queryDDL ||
                    !transportRequest.trim() ||
                    !sapPackage.trim() ||
                    adtStatus?.write_enabled === false
                  }
                  onClick={() => void handlePushToADT('BOTH')}
                  className="px-5 py-2.5 rounded-xl bg-[#00A878] hover:bg-[#00A878]/90 disabled:opacity-50 text-white text-xs font-bold inline-flex items-center gap-2 shadow-xs transition"
                >
                  {isPushing ? <Loader2 className="w-4 h-4 animate-spin" /> : <Upload className="w-4 h-4" />}
                  {isPushing ? 'Pushing to Eclipse ADT...' : 'Push Both Cube & Query'}
                </button>
              </div>
            </div>

            {/* Push Status Cards */}
            {pushResult && (
              <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
                {[pushResult.cube, pushResult.query].filter(Boolean).map((obj) => (
                  <div
                    key={obj!.name}
                    className={`p-4 rounded-xl border space-y-2 ${
                      obj!.success ? 'bg-emerald-50/60 border-emerald-200' : 'bg-red-50/60 border-red-200'
                    }`}
                  >
                    <div className="flex items-center justify-between">
                      <span className="font-mono font-bold text-[#0F2747]">{obj!.name}</span>
                      <span className="text-[10px] font-mono font-bold px-2 py-0.5 rounded bg-white border border-[#D9E4F0]">
                        {obj!.activation_status}
                      </span>
                    </div>
                    <div className="flex flex-wrap gap-2 text-[10px]">
                      <span className={obj!.shell_created ? 'text-emerald-700' : 'text-[#5F7187]'}>
                        {obj!.shell_created ? '✓' : '○'} Shell
                      </span>
                      <span className={obj!.source_uploaded ? 'text-emerald-700' : 'text-[#5F7187]'}>
                        {obj!.source_uploaded ? '✓' : '○'} Uploaded
                      </span>
                      <span className={obj!.source_verified ? 'text-emerald-700' : 'text-[#5F7187]'}>
                        {obj!.source_verified ? '✓' : '○'} Verified
                      </span>
                    </div>
                    {obj!.errors.length > 0 && (
                      <div className="text-red-700 space-y-0.5">
                        {obj!.errors.map((e, i) => (
                          <div key={i}>• {e}</div>
                        ))}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
};
