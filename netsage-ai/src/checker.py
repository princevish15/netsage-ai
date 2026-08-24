"""
checker.py
Deterministic rule-verification engine for NetSage AI.

This module NEVER calls an LLM. It applies known regex / keyword rules against
`show_outputs` and `topology_note` text to catch well-understood fault
signatures deterministically (fast, free, 100% reproducible). Its findings are
passed to engine.py, which decides whether to skip the LLM call entirely or
use the findings as grounding context for the LLM call.
"""

from __future__ import annotations
import re
from dataclasses import dataclass, field
from typing import Optional


@dataclass
class CheckResult:
    status: str  # "ERRORS_DETECTED" or "NO_ERRORS_DETECTED"
    fault_type: Optional[str] = None
    matched_rule: Optional[str] = None
    evidence: Optional[str] = None
    osi_layer: Optional[str] = None
    suggested_next_command: Optional[str] = None
    suggested_fix_steps: list = field(default_factory=list)


# Each rule: (name, regex pattern, fault_type, osi_layer, next_command, fix_steps)
RULES = [
    (
        "interface_admin_down",
        re.compile(r"(GigabitEthernet|FastEthernet|Serial|Vlan)\S*\s+is administratively down", re.I),
        "Interface/Sub-interface administratively down",
        "Layer 2/3",
        "show ip interface brief",
        ["configure terminal", "interface {iface}", "no shutdown", "end"],
    ),
    (
        "dhcp_pool_exhausted",
        re.compile(r"total addresses\s+(\d+).*?leased\s+(\d+)", re.I | re.S),
        "DHCP Scope Pool Exhaustion",
        "Layer 7",
        "show ip dhcp pool",
        ["configure terminal", "ip dhcp pool <POOL_NAME>", "network <larger subnet> <mask>", "end"],
    ),
    (
        "dns_disabled",
        re.compile(r"no ip domain-lookup|ip name-server\s+\S+\s+not active", re.I),
        "DNS service disabled or unreachable",
        "Layer 7",
        "show running-config | include domain",
        ["configure terminal", "ip domain-lookup", "ip name-server <dns_ip>", "end"],
    ),
    (
        "ospf_hello_mismatch",
        re.compile(r"hello-interval\s+(\d+).*hello-interval\s+(\d+)", re.I | re.S),
        "OSPF Hello/Dead Timer Mismatch",
        "Layer 3",
        "show ip ospf interface",
        ["configure terminal", "interface <iface>", "ip ospf hello-interval <matching_value>", "end"],
    ),
    (
        "acl_deny_blocking",
        re.compile(r"access-list\s+\d+\s+deny\s+tcp", re.I),
        "Extended ACL blocking required traffic",
        "Layer 4",
        "show access-lists",
        ["configure terminal", "no access-list <acl_num> deny ...", "access-list <acl_num> permit ...", "end"],
    ),
    (
        "nat_overload_missing",
        re.compile(r"ip nat inside source list\s+\d+\s+interface\s+\S+(?!.*overload)", re.I),
        "NAT Overload/PAT keyword missing",
        "Layer 3",
        "show ip nat translations",
        ["configure terminal", "ip nat inside source list <acl> interface <iface> overload", "end"],
    ),
    (
        "nat_direction_missing",
        re.compile(r"ip nat inside source static.*missing ip nat inside", re.I),
        "NAT interface direction (inside/outside) missing",
        "Layer 3",
        "show ip nat statistics",
        ["configure terminal", "interface <inside_iface>", "ip nat inside", "end"],
    ),
    (
        "vlan_trunk_pruned",
        re.compile(r"switchport trunk allowed vlan\s+[\d,\s]+", re.I),
        "VLAN pruned/missing from trunk allowed list",
        "Layer 2",
        "show interfaces trunk",
        ["configure terminal", "interface <trunk_iface>", "switchport trunk allowed vlan add <vlan_id>", "end"],
    ),
    (
        "trunk_native_vlan_mismatch",
        re.compile(r"switchport trunk native vlan\s+(\d+).*switchport trunk native vlan\s+(\d+)", re.I | re.S),
        "Native VLAN Mismatch on trunk link",
        "Layer 2",
        "show interfaces trunk",
        ["configure terminal", "interface <trunk_iface>", "switchport trunk native vlan <matching_id>", "end"],
    ),
    (
        "access_port_wrong_vlan",
        re.compile(r"switchport access vlan\s+(\d+)", re.I),
        "Switch port assigned to wrong access VLAN",
        "Layer 2",
        "show vlan brief",
        ["configure terminal", "interface <iface>", "switchport access vlan <correct_id>", "end"],
    ),
    (
        "trunk_configured_as_access",
        re.compile(r"switchport mode access", re.I),
        "Inter-switch link configured as access instead of trunk",
        "Layer 2",
        "show interfaces switchport",
        ["configure terminal", "interface <iface>", "switchport mode trunk", "end"],
    ),
    (
        "svi_shutdown",
        re.compile(r"interface Vlan1;?.*shutdown", re.I | re.S),
        "Management SVI interface in shutdown state",
        "Layer 2",
        "show ip interface brief | include Vlan",
        ["configure terminal", "interface Vlan1", "no shutdown", "end"],
    ),
    (
        "ospf_passive_interface",
        re.compile(r"passive-interface\s+\S+", re.I),
        "Passive interface enabled on an active OSPF link",
        "Layer 3",
        "show ip ospf interface brief",
        ["configure terminal", "router ospf 1", "no passive-interface <iface>", "end"],
    ),
    (
        "dhcp_helper_missing",
        re.compile(r"missing ip helper-address", re.I),
        "Missing IP Helper-Address for DHCP Relay",
        "Layer 7",
        "show running-config interface",
        ["configure terminal", "interface <iface>", "ip helper-address <dhcp_server_ip>", "end"],
    ),
    (
        "static_route_bad_nexthop",
        re.compile(r"ip route\s+\S+\s+\S+\s+\S+.*unreachable", re.I),
        "Invalid static route next-hop IP address",
        "Layer 3",
        "show ip route static",
        ["configure terminal", "no ip route <net> <mask> <bad_nexthop>", "ip route <net> <mask> <correct_nexthop>", "end"],
    ),
    (
        "acl_missing_port",
        re.compile(r"missing (port|ftp control port|ssl/tls port)", re.I),
        "ACL missing a required permit rule for a specific port",
        "Layer 4",
        "show access-lists",
        ["configure terminal", "access-list <acl_num> permit tcp <src> <dst> eq <port>", "end"],
    ),
    (
        "duplicate_ip",
        re.compile(r"%IP-4-DUP_ADDR", re.I),
        "Duplicate IP Address Assignment",
        "Layer 3",
        "show ip arp",
        ["Identify duplicate host", "Reassign a unique static IP or convert to DHCP", "Verify with 'show ip arp'"],
    ),
    (
        "vtp_domain_mismatch",
        re.compile(r"vtp domain\s+(\S+).*vtp domain\s+(\S+)", re.I | re.S),
        "VTP Domain Name Mismatch (case-sensitive)",
        "Layer 2",
        "show vtp status",
        ["configure terminal", "vtp domain <exact_matching_name>", "end"],
    ),
    (
        "dai_trust_missing",
        re.compile(r"ip arp inspection trust missing", re.I),
        "Uplink trunk port not configured as DAI trusted",
        "Layer 2",
        "show ip arp inspection interfaces",
        ["configure terminal", "interface <uplink_iface>", "ip arp inspection trust", "end"],
    ),
    (
        "port_security_violation",
        re.compile(r"%PORT_SECURITY-2-PSECURE_VIOLATION", re.I),
        "Port security violation — port placed in err-disabled state",
        "Layer 2",
        "show port-security interface",
        ["configure terminal", "interface <iface>", "shutdown", "no shutdown", "end"],
    ),
    (
        "hsrp_timer_mismatch",
        re.compile(r"standby\s+\d+\s+priority\s+\d+\s+hello\s+(\d+).*standby\s+\d+\s+priority\s+\d+\s+hello\s+(\d+)", re.I | re.S),
        "HSRP Timer Mismatch between peers",
        "Layer 3",
        "show standby brief",
        ["configure terminal", "interface <iface>", "standby 1 timers <matching_hello> <matching_hold>", "end"],
    ),
    (
        "subinterface_encap_missing",
        re.compile(r"missing encapsulation dot1[qQ]", re.I),
        "Missing 802.1Q encapsulation on sub-interface",
        "Layer 2/3",
        "show interfaces | include encapsulation",
        ["configure terminal", "interface <sub_iface>", "encapsulation dot1Q <vlan_id>", "end"],
    ),
    (
        "ipv6_ra_suppressed",
        re.compile(r"ipv6 nd suppress-ra", re.I),
        "IPv6 Router Advertisements (RA) suppressed",
        "Layer 3",
        "show ipv6 interface",
        ["configure terminal", "interface <iface>", "no ipv6 nd suppress-ra", "end"],
    ),
    (
        "cdp_disabled",
        re.compile(r"no cdp run", re.I),
        "CDP disabled globally on device",
        "Layer 2",
        "show cdp neighbors",
        ["configure terminal", "cdp run", "end"],
    ),
    (
        "gateway_misconfig",
        re.compile(r"Default Gateway\s+\d+\.\d+\.\d+\.\d+", re.I),
        "Host default gateway misconfiguration",
        "Layer 3",
        "ipconfig /all (on host) or show running-config",
        ["Set the host's default gateway to the correct router interface IP", "Verify connectivity with ping"],
    ),
    (
        "radius_secret_mismatch",
        re.compile(r"radius-server host\s+\S+\s+key\s+\S+", re.I),
        "RADIUS shared secret mismatch",
        "Layer 7",
        "show run | include radius-server",
        ["configure terminal", "radius-server host <ip> key <matching_secret>", "end"],
    ),
    (
        "ospf_redistribution_missing_subnets",
        re.compile(r"redistribute\s+eigrp\s+\d+(?!.*subnets)", re.I),
        "OSPF redistribution missing 'subnets' keyword",
        "Layer 3",
        "show ip ospf",
        ["configure terminal", "router ospf 1", "redistribute eigrp <as> subnets", "end"],
    ),
]


def run_checker(show_outputs: str, topology_note: str = "") -> CheckResult:
    """
    Run all deterministic rules against the combined show_outputs +
    topology_note text. Returns the FIRST matching rule (rules are ordered
    roughly by specificity). If nothing matches, returns NO_ERRORS_DETECTED,
    signaling engine.py to fall back to pure LLM inference.
    """
    combined_text = f"{show_outputs}\n{topology_note}"

    for rule_name, pattern, fault_type, osi_layer, next_cmd, fix_steps in RULES:
        match = pattern.search(combined_text)
        if match:
            evidence_snippet = match.group(0).strip()
            return CheckResult(
                status="ERRORS_DETECTED",
                fault_type=fault_type,
                matched_rule=rule_name,
                evidence=evidence_snippet,
                osi_layer=osi_layer,
                suggested_next_command=next_cmd,
                suggested_fix_steps=fix_steps,
            )

    return CheckResult(status="NO_ERRORS_DETECTED")


if __name__ == "__main__":
    # Quick self-test against the bundled dataset
    import csv
    from pathlib import Path

    csv_path = Path(__file__).parent.parent / "data" / "cases.csv"
    matched, total = 0, 0
    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            total += 1
            result = run_checker(row["show_outputs"], row["topology_note"])
            flag = "✅" if result.status == "ERRORS_DETECTED" else "❌"
            if result.status == "ERRORS_DETECTED":
                matched += 1
            print(f"{flag} {row['case_id']}: {result.fault_type or 'no rule matched'}")
    print(f"\nDeterministic rule coverage: {matched}/{total} cases")
