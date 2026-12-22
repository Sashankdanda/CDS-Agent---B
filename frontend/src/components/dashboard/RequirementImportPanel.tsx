import React, { useRef, useState } from 'react';
import {
  AlertCircle,
  ArrowRight,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  FileSpreadsheet,
  Loader2,
  RefreshCw,
  ShieldAlert,
  Trash2,
  Upload,
} from 'lucide-react';
import {
  ExcelImportResponse,
  MetadataVerificationStatus,
  RequiredFieldPayload,
} from '../../types';

const MAX_UPLOAD_BYTES = 10 * 1024 * 1024; // Matches backend MAX_UPLOAD_BYTES (10 MB)
const ALLOWED_EXTENSIONS = ['.xlsx', '.csv'];

function formatFileSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

function getVerificationBadge(status: MetadataVerificationStatus) {
  switch (status) {
    case 'VERIFIED_IN_CATALOG':
    case 'VERIFIED_IN_ADT':
      return {
        label: status,
        className: 'bg-emerald-50 text-emerald-700 border-emerald-300',
      };
    case 'PARTIAL':
      return {
        label: status,
        className: 'bg-sky-50 text-sky-700 border-sky-300',
      };
    case 'NOT_FOUND':
      return {
        label: status,
        className: 'bg-red-50 text-red-700 border-red-300',
      };
    case 'REQUIRES_VALIDATION':
    default:
      return {
        label: status || 'REQUIRES_VALIDATION',
        className: 'bg-amber-50 text-amber-800 border-amber-300',
      };
  }
}

interface RequirementImportPanelProps {
  selectedDomains: string[];
  availableDomains: string[];
  onToggleDomain: (domain: string) => void;
  selectedFile: File | null;
  onFileChange: (file: File | null) => void;
  importResult: ExcelImportResponse | null;
  isUploading: boolean;
  uploadError: string | null;
  onUploadError: (msg: string | null) => void;
  onAnalyzeUpload: (file: File, sheetName?: string) => void;
  onProceedToFields: (result: ExcelImportResponse) => void;
}

export const RequirementImportPanel: React.FC<RequirementImportPanelProps> = ({
  selectedDomains,
  availableDomains,
  onToggleDomain,
  selectedFile,
  onFileChange,
  importResult,
  isUploading,
  uploadError,
  onUploadError,
  onAnalyzeUpload,
  onProceedToFields,
}) => {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [isDragging, setIsDragging] = useState(false);
  const [sheetNameInput, setSheetNameInput] = useState('');
  const [expandedParagraphIdx, setExpandedParagraphIdx] = useState<number | null>(null);

  const validateAndSelectFile = (file: File | null) => {
    if (!file) return;
    const lowerName = file.name.toLowerCase();
    const hasAllowedExt = ALLOWED_EXTENSIONS.some((ext) => lowerName.endsWith(ext));
    if (!hasAllowedExt) {
      onUploadError(
        `Unsupported file type for "${file.name}". Please upload a .xlsx or .csv file (legacy .xls, .pdf, and .docx are not supported).`
      );
      return;
    }
    if (file.size === 0) {
      onUploadError(`"${file.name}" is empty. Please select a file containing requirement rows.`);
      return;
    }
    if (file.size > MAX_UPLOAD_BYTES) {
      onUploadError(
        `"${file.name}" (${formatFileSize(file.size)}) exceeds the 10 MB upload limit.`
      );
      return;
    }
    onUploadError(null);
    onFileChange(file);
  };

  const handleDrop = (e: React.DragEvent<HTMLDivElement>) => {
    e.preventDefault();
    setIsDragging(false);
    const dropped = e.dataTransfer.files?.[0];
    if (dropped) validateAndSelectFile(dropped);
  };

  const handleRemoveFile = () => {
    onFileChange(null);
    onUploadError(null);
    setSheetNameInput('');
    if (inputRef.current) inputRef.current.value = '';
  };

  const analysis = importResult?.analysis;
  const requiredFields: RequiredFieldPayload[] = analysis?.required_fields || [];
  const rowResults = analysis?.requirement_results || [];
  const parsedRows = importResult?.rows || [];

  const ambiguousOrPendingFields = requiredFields.filter(
    (f) => f.verification_status === 'REQUIRES_VALIDATION' || f.verification_status === 'PARTIAL'
  );

  // Pair each parsed row with its corresponding independent analysis result
  const pairedRequirements = parsedRows.map((row, idx) => {
    const matched =
      rowResults.find(
        (rr) =>
          (row.source_row_number != null && rr.source_row_number === row.source_row_number) ||
          (row.source_requirement_id && rr.source_requirement_id === row.source_requirement_id)
      ) || rowResults[idx];

    const rowFields = requiredFields.filter((f) => {
      if (row.source_requirement_id && f.source_requirement_id) {
        return f.source_requirement_id === row.source_requirement_id;
      }
      if (row.source_row_number != null && f.source_row_number != null) {
        return f.source_row_number === row.source_row_number;
      }
      return false;
    });

    const measures = rowFields.filter(
      (f) => f.semantic_type === 'MEASURE' && f.classification !== 'Calculated Measure'
    );
    const calcMeasures = rowFields.filter(
      (f) => f.semantic_type === 'MEASURE' && f.classification === 'Calculated Measure'
    );
    const dimensions = rowFields.filter((f) => f.semantic_type === 'DIMENSION');

    return { row, matched, rowFields, measures, calcMeasures, dimensions };
  });

  return (
    <div className="space-y-6">
      {/* Domain Selection (shared with Natural Language mode) */}
      <div>
        <label className="text-xs font-bold text-[#0F2747] block mb-2">
          Business Domains (Optional — guides domain-isolated mapping)
        </label>
        <div className="flex flex-wrap gap-2">
          {availableDomains.map((domain) => {
            const isSelected = selectedDomains.includes(domain);
            return (
              <button
                key={domain}
                type="button"
                onClick={() => onToggleDomain(domain)}
                className={`px-3.5 py-1.5 rounded-full text-xs font-medium transition flex items-center gap-1.5 ${
                  isSelected
                    ? 'bg-[#0A6ED1] text-white shadow-xs'
                    : 'bg-white border border-[#D9E4F0] text-[#0F2747] hover:bg-[#F4F8FC]'
                }`}
              >
                {isSelected ? <Check className="w-3 h-3" /> : null}
                {domain}
              </button>
            );
          })}
        </div>
      </div>

      {/* Dropzone & File Selection */}
      <div className="space-y-3 max-w-3xl">
        <input
          ref={inputRef}
          type="file"
          accept=".xlsx,.csv"
          className="hidden"
          onChange={(e) => validateAndSelectFile(e.target.files?.[0] || null)}
        />

        {!selectedFile ? (
          <div
            onDragOver={(e) => {
              e.preventDefault();
              setIsDragging(true);
            }}
            onDragLeave={() => setIsDragging(false)}
            onDrop={handleDrop}
            onClick={() => inputRef.current?.click()}
            className={`cursor-pointer border-2 border-dashed rounded-2xl p-8 text-center transition ${
              isDragging
                ? 'border-[#0A6ED1] bg-[#0A6ED1]/5'
                : 'border-[#D9E4F0] bg-[#F4F8FC]/60 hover:border-[#0A6ED1]/60 hover:bg-[#F4F8FC]'
            }`}
          >
            <div className="w-12 h-12 rounded-full bg-white border border-[#D9E4F0] flex items-center justify-center mx-auto mb-3 text-[#0A6ED1] shadow-2xs">
              <Upload className="w-5 h-5" />
            </div>
            <p className="text-xs font-bold text-[#0F2747]">
              Drag &amp; drop an Excel (<span className="font-mono">.xlsx</span>) or CSV (
              <span className="font-mono">.csv</span>) file here
            </p>
            <p className="text-[11px] text-[#5F7187] mt-1">
              or click to browse • Maximum file size: 10 MB • Legacy .xls, .pdf, and .docx excluded
            </p>
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                inputRef.current?.click();
              }}
              className="mt-4 px-4 py-2 rounded-lg bg-white border border-[#D9E4F0] hover:bg-[#F4F8FC] text-xs font-semibold text-[#0A6ED1] inline-flex items-center gap-1.5 shadow-2xs"
            >
              <FileSpreadsheet className="w-3.5 h-3.5" />
              Select Excel / CSV File
            </button>
          </div>
        ) : (
          <div className="rounded-xl border border-[#D9E4F0] bg-[#F4F8FC] p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
            <div className="flex items-center gap-3 min-w-0">
              <div className="w-10 h-10 rounded-lg bg-white border border-[#D9E4F0] flex items-center justify-center text-[#00A878] shrink-0">
                <FileSpreadsheet className="w-5 h-5" />
              </div>
              <div className="min-w-0">
                <div className="text-xs font-bold text-[#0F2747] truncate">{selectedFile.name}</div>
                <div className="text-[11px] text-[#5F7187] font-mono">
                  {formatFileSize(selectedFile.size)} •{' '}
                  {selectedFile.name.toLowerCase().endsWith('.csv') ? 'CSV' : 'XLSX'}
                </div>
              </div>
            </div>
            <div className="flex items-center gap-2 shrink-0">
              <button
                type="button"
                onClick={() => inputRef.current?.click()}
                disabled={isUploading}
                className="px-3 py-1.5 rounded-lg bg-white border border-[#D9E4F0] hover:bg-[#F4F8FC] text-[11px] font-semibold text-[#0F2747] inline-flex items-center gap-1"
              >
                <RefreshCw className="w-3 h-3" />
                Replace
              </button>
              <button
                type="button"
                onClick={handleRemoveFile}
                disabled={isUploading}
                className="px-3 py-1.5 rounded-lg bg-white border border-red-200 hover:bg-red-50 text-[11px] font-semibold text-red-600 inline-flex items-center gap-1"
              >
                <Trash2 className="w-3 h-3" />
                Remove
              </button>
            </div>
          </div>
        )}

        {/* Optional sheet selector for .xlsx */}
        {selectedFile && selectedFile.name.toLowerCase().endsWith('.xlsx') && (
          <div className="flex flex-col sm:flex-row sm:items-center gap-2 text-xs">
            <label className="text-[11px] font-semibold text-[#5F7187] whitespace-nowrap">
              Worksheet Name (optional):
            </label>
            {importResult && importResult.sheet_names.length > 1 ? (
              <select
                value={sheetNameInput || importResult.selected_sheet || ''}
                onChange={(e) => {
                  const nextSheet = e.target.value;
                  setSheetNameInput(nextSheet);
                  onAnalyzeUpload(selectedFile, nextSheet || undefined);
                }}
                className="rounded-lg bg-white border border-[#D9E4F0] px-2.5 py-1.5 text-xs text-[#172B4D] outline-none focus:border-[#0A6ED1]"
              >
                {importResult.sheet_names.map((sn) => (
                  <option key={sn} value={sn}>
                    {sn}
                  </option>
                ))}
              </select>
            ) : (
              <input
                type="text"
                value={sheetNameInput}
                onChange={(e) => setSheetNameInput(e.target.value)}
                placeholder="Defaults to active worksheet"
                className="rounded-lg bg-white border border-[#D9E4F0] px-3 py-1.5 text-xs text-[#172B4D] outline-none focus:border-[#0A6ED1] max-w-xs"
              />
            )}
          </div>
        )}

        {/* Upload validation / backend error banner */}
        {uploadError && (
          <div className="p-3 bg-red-50 border border-red-200 rounded-xl flex items-start gap-2 text-xs text-red-700">
            <AlertCircle className="w-4 h-4 shrink-0 mt-0.5 text-red-600" />
            <span>{uploadError}</span>
          </div>
        )}

        {/* Action Button */}
        <div className="flex items-center justify-between pt-1">
          <span className="text-[11px] text-[#5F7187]">
            Rows are converted to ADLC-compatible requirement paragraphs and analyzed independently via{' '}
            <code className="font-mono text-[#0A6ED1]">POST /api/v1/requirements/import-excel</code>.
          </span>
          <button
            type="button"
            disabled={!selectedFile || isUploading}
            onClick={() =>
              selectedFile && onAnalyzeUpload(selectedFile, sheetNameInput.trim() || undefined)
            }
            className="px-5 py-2.5 rounded-xl bg-[#1677FF] hover:bg-[#0A6ED1] disabled:opacity-50 text-white text-xs font-semibold inline-flex items-center gap-2 shadow-sm transition whitespace-nowrap"
          >
            {isUploading ? (
              <Loader2 className="w-4 h-4 animate-spin" />
            ) : (
              <Upload className="w-4 h-4" />
            )}
            {isUploading ? 'Analyzing File...' : 'Upload & Analyze Requirements'}
          </button>
        </div>
      </div>

      {/* Analysis Results */}
      {importResult && analysis && (
        <div className="space-y-5 pt-4 border-t border-[#D9E4F0]">
          {/* Summary Bar */}
          <div className="bg-[#F4F8FC] border border-[#D9E4F0] rounded-xl p-4 flex flex-col lg:flex-row lg:items-center justify-between gap-3">
            <div className="space-y-1">
              <div className="flex flex-wrap items-center gap-2">
                <CheckCircle2 className="w-4 h-4 text-[#00A878]" />
                <span className="text-xs font-bold text-[#0F2747]">{importResult.filename}</span>
                <span className="text-[10px] font-mono font-bold px-2 py-0.5 rounded bg-white border border-[#D9E4F0] text-[#0A6ED1]">
                  {importResult.source_type}
                </span>
                {importResult.selected_sheet && (
                  <span className="text-[10px] font-mono px-2 py-0.5 rounded bg-white border border-[#D9E4F0] text-[#5F7187]">
                    Sheet: {importResult.selected_sheet}
                  </span>
                )}
                {analysis.s4hana_release && (
                  <span className="text-[10px] font-mono px-2 py-0.5 rounded bg-indigo-50 border border-indigo-200 text-indigo-700">
                    S/4HANA {analysis.s4hana_release}
                  </span>
                )}
              </div>
              <p className="text-[11px] text-[#5F7187]">
                {importResult.row_count} requirement(s) parsed • Primary Domain:{' '}
                <strong className="text-[#0F2747]">{analysis.domain || 'Unassigned'}</strong> •{' '}
                {requiredFields.length} required field(s) extracted •{' '}
                {ambiguousOrPendingFields.length} pending SAP metadata validation
              </p>
            </div>
            <button
              type="button"
              onClick={() => onProceedToFields(importResult)}
              disabled={requiredFields.length === 0}
              className="px-5 py-2.5 rounded-xl bg-[#00A878] hover:bg-[#00A878]/90 disabled:opacity-50 text-white text-xs font-bold inline-flex items-center gap-2 shadow-xs transition shrink-0"
            >
              Proceed to Required Fields ({requiredFields.length})
              <ArrowRight className="w-4 h-4" />
            </button>
          </div>

          {/* Warnings */}
          {(importResult.warnings.length > 0 || analysis.warnings.length > 0) && (
            <div className="p-3 bg-amber-50 border border-amber-200 rounded-xl text-[11px] text-amber-900 space-y-1">
              <div className="font-bold flex items-center gap-1.5">
                <ShieldAlert className="w-3.5 h-3.5 text-amber-700" />
                Warnings &amp; Parsing Notes
              </div>
              {[...importResult.warnings, ...analysis.warnings].map((w, idx) => (
                <div key={idx}>• {w}</div>
              ))}
            </div>
          )}

          {/* Individual Requirement Cards */}
          <div className="space-y-3">
            <h3 className="text-xs font-bold text-[#0F2747] uppercase tracking-wider">
              Individual Requirement Analysis ({pairedRequirements.length})
            </h3>
            <div className="grid grid-cols-1 gap-3">
              {pairedRequirements.map(({ row, matched, measures, calcMeasures, dimensions }, idx) => {
                const reqId = row.source_requirement_id || row.req_number || '';
                const isExpanded = expandedParagraphIdx === idx;
                return (
                  <div
                    key={`${reqId || 'row'}-${row.source_row_number ?? idx}`}
                    className="rounded-xl border border-[#D9E4F0] bg-white p-4 space-y-3 shadow-2xs"
                  >
                    <div className="flex flex-col sm:flex-row sm:items-start justify-between gap-2 border-b border-[#D9E4F0] pb-2.5">
                      <div className="space-y-1">
                        <div className="flex flex-wrap items-center gap-2">
                          {reqId ? (
                            <span className="font-mono text-[11px] font-bold px-2 py-0.5 rounded bg-[#0A6ED1]/10 text-[#0A6ED1] border border-[#0A6ED1]/30">
                              {reqId}
                            </span>
                          ) : (
                            <span className="font-mono text-[10px] px-2 py-0.5 rounded bg-gray-100 text-[#5F7187] border border-gray-200">
                              Row {row.source_row_number ?? idx + 1} (No Req ID)
                            </span>
                          )}
                          {matched?.domain && (
                            <span className="text-[10px] px-2 py-0.5 rounded bg-sky-50 text-sky-800 border border-sky-200 font-medium">
                              {matched.domain}
                            </span>
                          )}
                          {matched?.detected_tables?.map((tbl) => (
                            <span
                              key={tbl}
                              className="text-[10px] font-mono px-1.5 py-0.5 rounded bg-indigo-50 text-indigo-700 border border-indigo-200"
                            >
                              {tbl}
                            </span>
                          ))}
                        </div>
                        <p className="text-xs font-semibold text-[#0F2747]">
                          {row.req_details || 'No description provided'}
                        </p>
                      </div>
                      {matched?.paragraph_text && (
                        <button
                          type="button"
                          onClick={() => setExpandedParagraphIdx(isExpanded ? null : idx)}
                          className="text-[11px] text-[#0A6ED1] hover:underline inline-flex items-center gap-1 shrink-0"
                        >
                          {isExpanded ? (
                            <>
                              Hide Paragraph <ChevronUp className="w-3.5 h-3.5" />
                            </>
                          ) : (
                            <>
                              View Paragraph <ChevronDown className="w-3.5 h-3.5" />
                            </>
                          )}
                        </button>
                      )}
                    </div>

                    {/* Structured Row Metadata */}
                    <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2.5 text-[11px]">
                      <div className="bg-[#F4F8FC] rounded-lg p-2 border border-[#D9E4F0]">
                        <span className="text-[10px] uppercase font-bold text-[#5F7187] block">
                          Source System
                        </span>
                        <span className="text-[#172B4D] font-mono">
                          {row.system_to_get || 'Not specified'}
                        </span>
                      </div>
                      <div className="bg-[#F4F8FC] rounded-lg p-2 border border-[#D9E4F0]">
                        <span className="text-[10px] uppercase font-bold text-[#5F7187] block">
                          KPI Metrics
                        </span>
                        <span className="text-[#172B4D]">{row.kpi_details || 'Not specified'}</span>
                      </div>
                      <div className="bg-[#F4F8FC] rounded-lg p-2 border border-[#D9E4F0]">
                        <span className="text-[10px] uppercase font-bold text-[#5F7187] block">
                          KPI Conditions
                        </span>
                        <span className="text-[#172B4D]">
                          {row.kpi_conditions || 'Not specified'}
                        </span>
                      </div>
                      <div className="bg-[#F4F8FC] rounded-lg p-2 border border-[#D9E4F0]">
                        <span className="text-[10px] uppercase font-bold text-[#5F7187] block">
                          Dashboard Pages
                        </span>
                        <span className="text-[#172B4D]">
                          {row.dashboard_count_pages || matched?.dashboard_pages || 'Not specified'}
                        </span>
                      </div>
                      <div className="bg-[#F4F8FC] rounded-lg p-2 border border-[#D9E4F0]">
                        <span className="text-[10px] uppercase font-bold text-[#5F7187] block">
                          SME / Owner
                        </span>
                        <span className="text-[#172B4D]">{row.sme || 'Not specified'}</span>
                      </div>
                      <div className="bg-[#F4F8FC] rounded-lg p-2 border border-[#D9E4F0]">
                        <span className="text-[10px] uppercase font-bold text-[#5F7187] block">
                          Entities
                        </span>
                        <span className="text-[#172B4D]">
                          {matched?.entities?.length ? matched.entities.join(', ') : 'None detected'}
                        </span>
                      </div>
                    </div>

                    {/* Extracted Measures, Calculated Measures & Dimensions */}
                    <div className="grid grid-cols-1 md:grid-cols-3 gap-2.5 text-[11px]">
                      <div>
                        <span className="text-[10px] uppercase font-bold text-[#5F7187] block mb-1">
                          Measures ({measures.length || matched?.measures?.length || 0})
                        </span>
                        <div className="flex flex-wrap gap-1">
                          {(measures.length > 0
                            ? measures.map((m) => m.name)
                            : matched?.measures || []
                          ).map((name) => (
                            <span
                              key={name}
                              className="px-2 py-0.5 rounded bg-indigo-50 text-indigo-800 border border-indigo-200 font-mono text-[10px]"
                            >
                              {name}
                            </span>
                          ))}
                          {measures.length === 0 && (matched?.measures?.length || 0) === 0 && (
                            <span className="text-[#5F7187] italic">None</span>
                          )}
                        </div>
                      </div>
                      <div>
                        <span className="text-[10px] uppercase font-bold text-[#5F7187] block mb-1">
                          Calculated Measures ({calcMeasures.length})
                        </span>
                        <div className="flex flex-wrap gap-1">
                          {calcMeasures.map((m) => (
                            <span
                              key={m.name}
                              className="px-2 py-0.5 rounded bg-purple-50 text-purple-800 border border-purple-200 font-mono text-[10px]"
                            >
                              {m.name}
                            </span>
                          ))}
                          {calcMeasures.length === 0 && (
                            <span className="text-[#5F7187] italic">None</span>
                          )}
                        </div>
                      </div>
                      <div>
                        <span className="text-[10px] uppercase font-bold text-[#5F7187] block mb-1">
                          Dimensions ({dimensions.length || matched?.dimensions?.length || 0})
                        </span>
                        <div className="flex flex-wrap gap-1">
                          {(dimensions.length > 0
                            ? dimensions.map((d) => d.name)
                            : matched?.dimensions || []
                          ).map((name) => (
                            <span
                              key={name}
                              className="px-2 py-0.5 rounded bg-emerald-50 text-emerald-800 border border-emerald-200 font-mono text-[10px]"
                            >
                              {name}
                            </span>
                          ))}
                          {dimensions.length === 0 && (matched?.dimensions?.length || 0) === 0 && (
                            <span className="text-[#5F7187] italic">None</span>
                          )}
                        </div>
                      </div>
                    </div>

                    {isExpanded && matched?.paragraph_text && (
                      <pre className="mt-2 p-3 rounded-lg bg-[#F4F8FC] border border-[#D9E4F0] text-[11px] font-mono text-[#172B4D] whitespace-pre-wrap">
                        {matched.paragraph_text}
                      </pre>
                    )}
                  </div>
                );
              })}
            </div>
          </div>

          {/* SAP Technical Field Suggestions & Verification Table */}
          {requiredFields.length > 0 && (
            <div className="space-y-3">
              <div className="flex items-center justify-between">
                <h3 className="text-xs font-bold text-[#0F2747] uppercase tracking-wider">
                  SAP Technical Field Suggestions &amp; Verification Status ({requiredFields.length})
                </h3>
                <span className="text-[11px] text-[#5F7187]">
                  Catalog Checked: {analysis.metadata_validation?.catalog_available ? 'Yes' : 'No'} •
                  Verified: {analysis.metadata_validation?.verified_count ?? 0} • Pending Validation:{' '}
                  {analysis.metadata_validation?.requires_validation_count ?? requiredFields.length}
                </span>
              </div>
              <div className="overflow-x-auto border border-[#D9E4F0] rounded-xl bg-white shadow-2xs">
                <table className="w-full text-left border-collapse text-xs">
                  <thead>
                    <tr className="bg-[#F4F8FC] border-b border-[#D9E4F0] text-[10px] font-bold text-[#5F7187] uppercase tracking-wider">
                      <th className="py-2.5 px-3">Field</th>
                      <th className="py-2.5 px-3">Role / Discovery Type</th>
                      <th className="py-2.5 px-3">Suggested SAP Table / Field</th>
                      <th className="py-2.5 px-3">Req ID</th>
                      <th className="py-2.5 px-3">Verification Status</th>
                      <th className="py-2.5 px-3">Validation Note</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#D9E4F0]">
                    {requiredFields.map((field, idx) => {
                      const badge = getVerificationBadge(field.verification_status);
                      return (
                        <tr key={`${field.name}-${idx}`} className="hover:bg-[#F4F8FC]/60">
                          <td className="py-2.5 px-3">
                            <div className="font-mono font-bold text-[#0F2747]">{field.name}</div>
                            {field.concept && field.concept !== field.name && (
                              <div className="text-[10px] text-[#5F7187]">{field.concept}</div>
                            )}
                          </td>
                          <td className="py-2.5 px-3">
                            <div className="text-[11px] text-[#172B4D]">
                              {field.classification || field.semantic_type || 'Field'}
                            </div>
                            <span className="inline-block mt-0.5 text-[10px] font-mono px-1.5 py-0.5 rounded bg-[#0A6ED1]/10 text-[#0A6ED1] border border-[#0A6ED1]/20">
                              {field.field_type}
                            </span>
                          </td>
                          <td className="py-2.5 px-3 font-mono text-[11px]">
                            <div className="text-[#0F2747] font-semibold">
                              {field.suggested_sap_table || 'Unmapped'}
                            </div>
                            <div className="text-[#5F7187]">
                              {field.suggested_sap_field || 'Requires validation'}
                            </div>
                          </td>
                          <td className="py-2.5 px-3 font-mono text-[10px] text-[#5F7187]">
                            {field.source_requirement_id || field.req_number || '—'}
                          </td>
                          <td className="py-2.5 px-3">
                            <span
                              className={`inline-block text-[10px] font-mono font-bold px-2 py-0.5 rounded border ${badge.className}`}
                            >
                              {badge.label}
                            </span>
                          </td>
                          <td className="py-2.5 px-3 text-[11px] text-[#5F7187] max-w-sm">
                            {field.validation_note || '—'}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            </div>
          )}

          {/* Ambiguous Mappings Highlight */}
          {ambiguousOrPendingFields.some((f) =>
            (f.validation_note || '').toLowerCase().includes('ambiguous')
          ) && (
            <div className="p-3.5 bg-amber-50 border border-amber-200 rounded-xl space-y-1.5 text-[11px] text-amber-900">
              <div className="font-bold flex items-center gap-1.5">
                <ShieldAlert className="w-4 h-4 text-amber-700" />
                Ambiguous Mappings Requiring Business Confirmation
              </div>
              {ambiguousOrPendingFields
                .filter((f) => (f.validation_note || '').toLowerCase().includes('ambiguous'))
                .map((f, idx) => (
                  <div key={`${f.name}-${idx}`}>
                    <strong className="font-mono">{f.name}</strong> ({f.verification_status}):{' '}
                    {f.validation_note}
                  </div>
                ))}
            </div>
          )}
        </div>
      )}
    </div>
  );
};
