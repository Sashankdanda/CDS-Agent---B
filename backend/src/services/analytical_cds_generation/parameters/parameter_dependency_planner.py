"""Cross-layer analytical parameter dependency planner and validator.

Selectively adapted from ``cds-code-agent/backend/app/knowledge/parameters_registry.py``.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set

from src.services.analytical_cds_generation.parameters.parameter_registry import (
    PARAMETER_CATALOG,
    ParameterCatalogEntry,
)


class ParameterDependencyPlanner:
    """Selects required parameters and validates cross-layer parameter propagation."""

    @staticmethod
    def select_required_parameters(
        *,
        currency_conversion_required: bool = False,
        quantity_conversion_required: bool = False,
        requires_key_date: bool = False,
        requires_yoy: bool = False,
        requires_date_range: bool = False,
        explicit_parameters: Optional[List[str]] = None,
    ) -> List[ParameterCatalogEntry]:
        """Select only parameters genuinely required by the analytical model."""
        by_name = {p.parameter_name.lower(): p for p in PARAMETER_CATALOG}
        chosen: List[ParameterCatalogEntry] = []
        seen: Set[str] = set()

        def _add(name: str) -> None:
            key = name.lower()
            if key in seen:
                return
            seen.add(key)
            if key in by_name:
                chosen.append(by_name[key])
            else:
                chosen.append(
                    ParameterCatalogEntry(
                        parameter_name=name,
                        category="USER_DEFINED",
                        business_purpose="Requirement-driven user parameter",
                        data_type="abap.char(40)",
                        applicable_layers=["CUBE", "CONSUMPTION"],
                    )
                )

        if currency_conversion_required:
            _add("P_DisplayCurrency")
            _add("P_ExchangeRateType")
        if quantity_conversion_required:
            _add("P_TargetUnit")
        if requires_key_date:
            _add("P_KeyDate")
        if requires_yoy:
            _add("P_CurrentYear")
            _add("P_PreviousYear")
        if requires_date_range:
            _add("P_StartDate")
            _add("P_EndDate")
        for p in explicit_parameters or []:
            if p and p.strip():
                _add(p.strip())
        return chosen

    @staticmethod
    def build_dependency_graph(
        objects: List[Dict[str, Any]],
        known_ddic_types: Optional[Set[str]] = None,
    ) -> Dict[str, Any]:
        """Build cross-layer parameter graph detecting missing, duplicate, mismatched, cyclic, or invalid-type parameters."""
        errors: List[str] = []
        warnings: List[str] = []
        nodes: Dict[str, Dict[str, Any]] = {}
        edges: List[Dict[str, str]] = []

        catalog_types = {p.data_type.lower() for p in PARAMETER_CATALOG}
        if known_ddic_types:
            catalog_types.update(t.lower() for t in known_ddic_types)

        params_by_obj: Dict[str, Dict[str, str]] = {}
        param_names_by_obj: Dict[str, Dict[str, str]] = {}
        obj_by_name: Dict[str, Dict[str, Any]] = {}
        forwarding_by_obj: Dict[str, Dict[str, str]] = {}

        for obj in objects:
            name = str(obj.get("object_name", "")).upper()
            obj_by_name[name] = obj
            pmap: Dict[str, str] = {}
            display_names: Dict[str, str] = {}
            seen_lower: Set[str] = set()
            for p in obj.get("parameters") or []:
                pname = str(p.get("name") or p.get("parameter_name") or "").strip()
                ptype = str(p.get("data_type") or p.get("type") or "").strip()
                if not pname:
                    continue
                pl = pname.lower()
                if pl in seen_lower:
                    errors.append(f"Object '{name}' declares duplicate parameter '{pname}'.")
                seen_lower.add(pl)
                if ptype.lower() == "displaycurrency":
                    errors.append(
                        f"Object '{name}' parameter '{pname}' uses invalid DDIC element 'displaycurrency'; "
                        "use 'vdm_v_display_currency'."
                    )
                if ptype and not ptype.lower().startswith("abap.") and ptype.lower() not in catalog_types:
                    warnings.append(f"Parameter '{pname}' in '{name}' uses unverified DDIC type '{ptype}'.")
                pmap[pl] = ptype.lower()
                display_names.setdefault(pl, pname)
            params_by_obj[name] = pmap
            param_names_by_obj[name] = display_names
            forwarding_by_obj[name] = {
                str(k).strip().lower(): str(v).strip()
                for k, v in (obj.get("parameter_forwarding") or {}).items()
                if str(k).strip()
            }
            nodes[name] = {
                "object_name": name,
                "layer": str(obj.get("cds_layer", "")),
                "parameters": [display_names[k] for k in pmap],
            }

        def _is_dcl(obj_name: str) -> bool:
            obj = obj_by_name.get(obj_name)
            if not obj:
                return False
            return (
                str(obj.get("cds_layer", "")).upper() == "DCL"
                or str(obj.get("object_type", "")).upper() == "DCL"
            )

        def _is_locally_satisfied(forwarding_expr: str) -> bool:
            """Return True when a forwarding binding supplies a concrete/system value rather than re-exposing a parameter."""
            val = (forwarding_expr or "").strip().lower()
            return bool(val) and not val.startswith("$parameters.")

        # Cycle detection across non-DCL object dependencies (deterministic DFS)
        reported_cycles: Set[tuple[str, ...]] = set()
        visit_state: Dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done

        def _required_params_for_source(
            src_name: str,
            stack: List[str],
        ) -> Dict[str, tuple[str, str, str]]:
            """Return {param_key_lower: (canonical_name, type_lower, origin_object)} required by ``src_name``.

            Traverses upstream dependencies recursively while guarding against cycles.
            Parameters satisfied locally via non-``$parameters.`` bindings (e.g., literals or
            ``$session.system_date``) do not propagate upward.
            """
            if src_name not in obj_by_name or _is_dcl(src_name):
                return {}
            state = visit_state.get(src_name, 0)
            if state == 1:
                cycle_start = stack.index(src_name) if src_name in stack else 0
                cycle_path = tuple(stack[cycle_start:] + [src_name])
                if cycle_path not in reported_cycles:
                    reported_cycles.add(cycle_path)
                    errors.append(
                        f"Circular dependency detected in parameter graph: {' -> '.join(cycle_path)}."
                    )
                return {}

            required: Dict[str, tuple[str, str, str]] = {}
            # Own declared parameters are always required by direct consumers
            for pl, ptype in params_by_obj.get(src_name, {}).items():
                canonical = param_names_by_obj.get(src_name, {}).get(pl, pl)
                required[pl] = (canonical, ptype, src_name)

            visit_state[src_name] = 1
            src_obj = obj_by_name[src_name]
            src_fwd = forwarding_by_obj.get(src_name, {})
            for upstream in src_obj.get("source_objects") or []:
                up_u = str(upstream).strip().upper()
                if not up_u or _is_dcl(up_u):
                    continue
                up_reqs = _required_params_for_source(up_u, stack + [src_name])
                for pl, info in up_reqs.items():
                    if pl in required:
                        continue
                    if pl in src_fwd and _is_locally_satisfied(src_fwd[pl]):
                        continue
                    required[pl] = info
            visit_state[src_name] = 2
            return required

        # Check direct and transitive required source parameters for every non-DCL object
        for obj in objects:
            name = str(obj.get("object_name", "")).upper()
            if _is_dcl(name):
                continue
            own_params = params_by_obj.get(name, {})
            forwarding = forwarding_by_obj.get(name, {})
            for src in obj.get("source_objects") or []:
                src_u = str(src).strip().upper()
                if not src_u or _is_dcl(src_u):
                    continue
                required_from_src = _required_params_for_source(src_u, [name])
                for sp_lower, (canonical_name, s_type, origin_obj) in required_from_src.items():
                    if sp_lower not in own_params and sp_lower not in forwarding:
                        if origin_obj == src_u:
                            errors.append(
                                f"Object '{name}' depends on parameterized source '{src_u}' "
                                f"(param '{canonical_name}') without declaring or forwarding it."
                            )
                        else:
                            errors.append(
                                f"Object '{name}' depends on source '{src_u}' requiring upstream parameter "
                                f"'{canonical_name}' from '{origin_obj}' without declaring or forwarding it."
                            )
                    else:
                        edges.append({"from": name, "to": src_u, "parameter": canonical_name})
                        if (
                            sp_lower in own_params
                            and s_type
                            and own_params[sp_lower]
                            and own_params[sp_lower] != s_type
                        ):
                            errors.append(
                                f"Parameter type mismatch for '{canonical_name}': "
                                f"'{name}' has '{own_params[sp_lower]}', '{origin_obj}' expects '{s_type}'."
                            )

        return {"nodes": nodes, "edges": edges, "errors": errors, "warnings": warnings}

    @staticmethod
    def validate_propagation(objects: List[Dict[str, Any]]) -> List[str]:
        """Return cross-layer parameter propagation errors only."""
        return list(ParameterDependencyPlanner.build_dependency_graph(objects)["errors"])
