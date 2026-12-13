import os
import requests

BUFFER_API_URL = "https://api.buffer.com"


def buffer_graphql(api_key, query, variables=None):
    payload = {"query": query}
    if variables:
        payload["variables"] = variables
    resp = requests.post(
        BUFFER_API_URL,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        json=payload,
        timeout=30,
    )
    resp.raise_for_status()
    data = resp.json()
    if "errors" in data:
        raise RuntimeError(f"Buffer GraphQL errors: {data['errors']}")
    return data["data"]


def main():
    api_key = os.environ.get("BUFFER_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("BUFFER_API_KEY secret is missing in GitHub Secrets.")

    org_data = buffer_graphql(
        api_key,
        """
        query GetOrganizations {
          account {
            organizations {
              id
              name
            }
          }
        }
        """,
    )
    orgs = org_data.get("account", {}).get("organizations", [])
    if not orgs:
        raise RuntimeError("No Buffer organizations found for this API key.")

    print(f"Found {len(orgs)} Buffer organization(s):")
    for org in orgs:
        print(f"  Org: {org['name']} (ID: {org['id']})")
        ch_data = buffer_graphql(
            api_key,
            """
            query GetChannels($orgId: OrganizationId!) {
              channels(input: { organizationId: $orgId }) {
                id
                name
                service
                type
                isDisconnected
                isLocked
              }
            }
            """,
            {"orgId": org["id"]},
        )
        channels = ch_data.get("channels", [])
        if not channels:
            print("    No connected channels yet. Connect Instagram on buffer.com first.")
        for ch in channels:
            status = "OK"
            if ch.get("isDisconnected"):
                status = "DISCONNECTED (reconnect in Buffer)"
            elif ch.get("isLocked"):
                status = "LOCKED"
            print(
                f"    - Service: {ch['service']} | Type: {ch['type']} | "
                f"Name: {ch['name']} | Channel ID: {ch['id']} | Status: {status}"
            )


if __name__ == "__main__":
    main()
