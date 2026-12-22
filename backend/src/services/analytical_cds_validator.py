"""Reusable, release-aware pre-upload validator for ABAP CDS Cubes & Analytical Queries."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Any, Dict, List
from pydantic import BaseModel, Field


class CDSValidationFinding(BaseModel):
    object_name: str
    cds_layer: str
    error_code: str
    severity: str = "ERROR"  # ERROR | WARNING
    line_number: int = 0
    invalid_expression: str = ""
    reason: str
    suggested_correction: str = ""
    blocking: bool = True


class AnalyticalCDSValidator:
    """Static pre-upload validator for S/4HANA 2023 & 2025 Cubes and Analytical Queries."""

    def validate_query(self, object_name: str, ddl: str, sap_release: str = "2023") -> List[CDSValidationFinding]:
        findings: List[CDSValidationFinding] = []
        lines = ddl.splitlines()
        is_transient = bool(re.search(r"(?i)\bdefine\s+transient\s+view\s+entity\b", ddl))

        for idx, line in enumerate(lines, start=1):
            up = line.upper()
            if is_transient and re.search(r"\b(SUM|COUNT|AVG)\s*\(", up):
                findings.append(
                    CDSValidationFinding(
                        object_name=object_name,
                        cds_layer="ANALYTICAL_QUERY",
                        error_code="ANALYTICAL_QUERY_SQL_AGG_FORBIDDEN",
                        line_number=idx,
                        invalid_expression=line.strip(),
                        reason="SQL aggregate functions (SUM/COUNT/AVG) are not permitted inside transient analytical projection views.",
                        suggested_correction="Use @Aggregation.default / analytical formula annotations or push aggregation to the underlying Cube.",
                    )
                )
            if "@DEFAULTAGGREGATION" in up and "#COUNT_DISTINCT" in up:
                findings.append(
                    CDSValidationFinding(
                        object_name=object_name,
                        cds_layer="ANALYTICAL_QUERY",
                        error_code="INVALID_COUNT_DISTINCT_ANNOTATION",
                        line_number=idx,
                        invalid_expression=line.strip(),
                        reason="@DefaultAggregation: #COUNT_DISTINCT is not a valid standard annotation value.",
                        suggested_correction="Use @Aggregation.default: #COUNT_DISTINCT or exception aggregation on a Cube/dimension.",
                    )
                )
            if "RATIO_OF(" in up and "@SEMANTICS" not in ddl.upper():
                findings.append(
                    CDSValidationFinding(
                        object_name=object_name,
                        cds_layer="ANALYTICAL_QUERY",
                        error_code="UNVERIFIED_RATIO_OF_UNIT_SEMANTICS",
                        line_number=idx,
                        invalid_expression=line.strip(),
                        reason="RATIO_OF expression requires explicit unit/currency semantics.",
                        suggested_correction="Add @Semantics.quantity.unitOfMeasure or @Semantics.amount.currencyCode.",
                    )
                )
        return findings

    def validate_cube(self, object_name: str, ddl: str, sap_release: str = "2023") -> List[CDSValidationFinding]:
        findings: List[CDSValidationFinding] = []
        # Check unused parameters
        param_matches = re.findall(r"(?i)\b(P_[A-Za-z0-9_]+)\s*:", ddl)
        for p in set(param_matches):
            refs = len(re.findall(rf"\$parameters\.{re.escape(p)}\b|:\s*{re.escape(p)}\b", ddl, re.IGNORECASE))
            if refs == 0:
                findings.append(
                    CDSValidationFinding(
                        object_name=object_name,
                        cds_layer="ANALYTICAL_CUBE",
                        error_code="UNUSED_CDS_PARAMETER",
                        invalid_expression=p,
                        reason=f"Parameter '{p}' is declared but never referenced in the Cube.",
                        suggested_correction=f"Remove unused parameter '{p}' or bind it in a WHERE/expression clause.",
                    )
                )
        # Check unused left outer join aliases
        join_aliases = re.findall(r"(?i)\bleft\s+outer\s+join\s+[A-Za-z0-9_/]+\s+as\s+([A-Za-z0-9_]+)", ddl)
        body_after_brace = ddl.split("{", 1)[1] if "{" in ddl else ""
        for alias in join_aliases:
            if not re.search(rf"\b{re.escape(alias)}\.", body_after_brace):
                findings.append(
                    CDSValidationFinding(
                        object_name=object_name,
                        cds_layer="ANALYTICAL_CUBE",
                        error_code="UNUSED_JOIN_ALIAS",
                        invalid_expression=alias,
                        reason=f"Left outer join alias '{alias}' has no projected fields in the Cube output.",
                        suggested_correction=f"Remove unused join '{alias}' or project required fields from it.",
                    )
                )
        return findings


    def validate_cube_to_query_contract(
        self,
        cube_name: str,
        cube_ddl: str,
        query_name: str,
        query_ddl: str,
        sap_release: str = "2023",
    ) -> List[CDSValidationFinding]:
        """Extract exposed fields/parameters from Cube DDL and block Query references to missing fields."""
        findings = self.validate_cube(cube_name, cube_ddl, sap_release) + self.validate_query(query_name, query_ddl, sap_release)

        # Extract exposed Cube fields (alias after 'as <Field>' or bare identifier)
        cube_body = cube_ddl.split("{", 1)[1].rsplit("}", 1)[0] if "{" in cube_ddl and "}" in cube_ddl else ""
        cube_fields: set[str] = set()
        for line in cube_body.splitlines():
            clean = re.sub(r"//.*", "", line).strip().rstrip(",")
            if not clean or clean.startswith("@") or clean.startswith("_"):
                continue
            m_as = re.search(r"(?i)\bas\s+([A-Za-z0-9_]+)\s*$", clean)
            if m_as:
                cube_fields.add(m_as.group(1).lower())
            else:
                m_id = re.search(r"(?:^|\.)([A-Za-z0-9_]+)\s*$", clean)
                if m_id:
                    cube_fields.add(m_id.group(1).lower())

        # Extract Query projected source fields (bare identifiers in projection body, excluding calculated 'as ...')
        query_body = query_ddl.split("{", 1)[1].rsplit("}", 1)[0] if "{" in query_ddl and "}" in query_ddl else ""
        for idx, line in enumerate(query_body.splitlines(), start=1):
            clean = re.sub(r"//.*", "", line).strip().rstrip(",")
            if not clean or clean.startswith("@") or clean.startswith("virtual "):
                continue
            if re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", clean):
                if clean.lower() not in cube_fields:
                    findings.append(
                        CDSValidationFinding(
                            object_name=query_name,
                            cds_layer="ANALYTICAL_QUERY",
                            error_code="CROSS_LAYER_MISSING_CUBE_FIELD",
                            line_number=idx,
                            invalid_expression=clean,
                            reason=f"Query references '{clean}', which is not exposed by Cube '{cube_name}'.",
                            suggested_correction=f"Expose '{clean}' in Cube '{cube_name}' or map to an exposed Cube field.",
                        )
                    )
        return findings


def parse_adt_http_error_xml(xml_text: str, http_status: int = 400) -> Dict[str, Any]:
    """Extract exception type, SAP message class/number (e.g. DDLS 050), and message from ADT XML."""
    out: Dict[str, Any] = {"http_status": http_status, "exception_type": "", "msg_class": "", "msg_number": "", "message": xml_text[:300]}
    try:
        root = ET.fromstring(xml_text.strip())
        for el in root.iter():
            tag = el.tag.split("}")[-1].lower()
            txt = (el.text or "").strip()
            if tag == "type" and txt:
                out["exception_type"] = txt
            elif tag == "message" and txt:
                out["message"] = txt
            elif tag == "id" and txt and not out["msg_class"]:
                out["msg_class"] = txt
            elif tag == "number" and txt and not out["msg_number"]:
                out["msg_number"] = txt
    except ET.ParseError:
        pass
    return out
