
import pytest
from rest_framework.test import APIClient


@pytest.mark.django_db
def test_openapi_schema_contains_incident_submission_endpoint():
    client = APIClient()

    response = client.get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200

    schema = response.json()

    assert "/api/v1/incidents/" in schema["paths"]
    assert "post" in schema["paths"]["/api/v1/incidents/"]


@pytest.mark.django_db
def test_openapi_schema_documents_ticket_priority_endpoint():
    response = APIClient().get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200
    priority_endpoint = response.json()["paths"][
        "/api/v1/technician/tickets/{ticket_number}/priority/"
    ]["patch"]
    assert priority_endpoint["tags"] == ["Tickets"]
    assert "requestBody" in priority_endpoint
    assert "200" in priority_endpoint["responses"]


@pytest.mark.django_db
def test_openapi_schema_documents_help_and_department_subcategory_endpoints():
    response = APIClient().get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200

    paths = response.json()["paths"]

    assert "/api/v1/help/" in paths
    assert "/api/v1/help/{key}/" in paths
    assert "/api/v1/departments/{id}/subcategories/" in paths


@pytest.mark.django_db
def test_openapi_schema_groups_endpoints_by_resource():
    response = APIClient().get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200

    schema = response.json()
    expected_tags = [
        "Categories",
        "Incident Subcategories",
        "Departments",
        "Incidents",
        "Notifications",
        "Profile",
        "Services",
        "Campuses",
        "FAQs",
        "Settings",
        "Tickets",
        "Requisitions",
        "SLA Escalations",
        "RCAs",
        "Routing Rules",
        "SLA Targets",
        "Executive Reports",
        "Department Reports",
        "Audit Log",
        "Resources",
        "Overview",
        "Certificates",
    ]

    assert [tag["name"] for tag in schema["tags"]] == expected_tags

    actual_tags = {
        tag
        for path, operations in schema["paths"].items()
        if path.startswith("/api/v1/")
        for operation in operations.values()
        if isinstance(operation, dict) and "operationId" in operation
        for tag in operation.get("tags", [])
    }

    assert actual_tags == set(expected_tags)


@pytest.mark.django_db
def test_openapi_schema_documents_incident_request_body():
    response = APIClient().get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200

    schema = response.json()
    incident_endpoint = schema["paths"]["/api/v1/incidents/"]["post"]

    assert "requestBody" in incident_endpoint


@pytest.mark.django_db
def test_openapi_schema_documents_incident_response():
    response = APIClient().get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200

    schema = response.json()
    incident_endpoint = schema["paths"]["/api/v1/incidents/"]["post"]

    assert "201" in incident_endpoint["responses"]


@pytest.mark.django_db
def test_openapi_schema_incident_response_uses_incident_schema():
    response = APIClient().get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200

    schema = response.json()
    incident_endpoint = schema["paths"]["/api/v1/incidents/"]["post"]

    response_schema = incident_endpoint["responses"]["201"]["content"][
        "application/json"
    ]["schema"]

    assert response_schema["$ref"] == "#/components/schemas/Incident"


@pytest.mark.django_db
def test_openapi_schema_documents_category_response():
    response = APIClient().get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200

    schema = response.json()
    category_endpoint = schema["paths"]["/api/v1/categories/"]["get"]

    assert "200" in category_endpoint["responses"]

    response_schema = category_endpoint["responses"]["200"]["content"][
        "application/json"
    ]["schema"]

    assert response_schema["items"]["$ref"] == "#/components/schemas/Category"


@pytest.mark.django_db
def test_openapi_schema_documents_category_write_operations():
    response = APIClient().get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200

    schema = response.json()

    collection_operations = schema["paths"]["/api/v1/categories/"]
    assert collection_operations["post"]["tags"] == ["Categories"]
    assert "201" in collection_operations["post"]["responses"]

    detail_operations = schema["paths"]["/api/v1/categories/{id}/"]
    assert set(detail_operations) == {"put", "patch", "delete"}
    assert all(
        operation["tags"] == ["Categories"]
        for operation in detail_operations.values()
    )


@pytest.mark.django_db
def test_openapi_schema_documents_department_write_operations():
    response = APIClient().get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200

    paths = response.json()["paths"]

    department_collection = paths["/api/v1/departments/"]
    assert department_collection["post"]["tags"] == ["Departments"]
    assert "201" in department_collection["post"]["responses"]

    department_detail = paths["/api/v1/departments/{id}/"]
    assert set(department_detail) == {"get", "put", "patch", "delete"}
    assert all(
        operation["tags"] == ["Departments"]
        for operation in department_detail.values()
    )


@pytest.mark.django_db
def test_openapi_schema_documents_popular_department_post():
    response = APIClient().get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200

    popular_department_operations = response.json()["paths"][
        "/api/v1/departments/popular/"
    ]

    assert popular_department_operations["post"]["tags"] == ["Departments"]
    assert "requestBody" in popular_department_operations["post"]
    assert "201" in popular_department_operations["post"]["responses"]


@pytest.mark.django_db
def test_openapi_schema_documents_incident_subcategory_and_service_category_writes():
    response = APIClient().get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200

    schema = response.json()
    paths = schema["paths"]

    incident_subcategories = paths[
        "/api/v1/categories/{category_id}/subcategories/"
    ]
    assert incident_subcategories["post"]["tags"] == [
        "Incident Subcategories"
    ]

    incident_subcategory_detail = paths["/api/v1/subcategories/{id}/"]
    assert set(incident_subcategory_detail) == {"put", "patch", "delete"}
    assert all(
        operation["tags"] == ["Incident Subcategories"]
        for operation in incident_subcategory_detail.values()
    )

    service_categories = paths["/api/v1/service-categories/"]
    assert service_categories["post"]["tags"] == ["Services"]
    assert service_categories["post"].get("security", []) == []

    service_category_detail = paths["/api/v1/service-categories/{id}/"]
    assert set(service_category_detail) == {"put", "patch", "delete"}
    assert all(
        operation["tags"] == ["Services"]
        for operation in service_category_detail.values()
    )
    assert {"basicAuth": []} in service_category_detail["put"]["security"]


@pytest.mark.django_db
def test_openapi_schema_documents_subcategory_response():
    response = APIClient().get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200

    schema = response.json()

    subcategory_endpoint = schema["paths"][
        "/api/v1/categories/{category_id}/subcategories/"
    ]["get"]

    assert "200" in subcategory_endpoint["responses"]

    response_schema = subcategory_endpoint["responses"]["200"]["content"][
        "application/json"
    ]["schema"]

    assert response_schema["items"]["$ref"] == (
        "#/components/schemas/Subcategory"
    )


@pytest.mark.django_db
def test_openapi_schema_documents_service_request():
    response = APIClient().get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200

    schema = response.json()

    assert "/api/v1/services/" in schema["paths"]

    service_endpoint = schema["paths"]["/api/v1/services/"]["post"]

    assert "requestBody" in service_endpoint

    request_schema = service_endpoint["requestBody"]["content"][
        "application/json"
    ]["schema"]

    assert request_schema["$ref"] == "#/components/schemas/Ticket"
    assert "201" in service_endpoint["responses"]

    response_schema = service_endpoint["responses"]["201"]["content"][
        "application/json"
    ]["schema"]

    assert response_schema["$ref"] == "#/components/schemas/Ticket"


@pytest.mark.django_db
def test_openapi_schema_documents_incident_history_endpoint():
    response = APIClient().get(
        "/schema/",
        HTTP_ACCEPT="application/json",
    )

    assert response.status_code == 200

    schema = response.json()
    history_path = "/api/v1/incidents/history/"

    assert history_path in schema["paths"]

    history_endpoint = schema["paths"][history_path]

    assert "get" in history_endpoint
    assert "200" in history_endpoint["get"]["responses"]

@pytest.mark.django_db
def test_openapi_schema_documents_work_notes_endpoint():
    response = APIClient().get("/schema/", HTTP_ACCEPT="application/json")

    assert response.status_code == 200

    paths = response.json()["paths"]
    notes = paths["/api/v1/technician/tickets/{ticket_number}/notes/"]

    assert "get" in notes
    assert "post" in notes

@pytest.mark.django_db
def test_openapi_schema_documents_requisitions_endpoint():
    response = APIClient().get("/schema/", HTTP_ACCEPT="application/json")

    assert response.status_code == 200

    paths = response.json()["paths"]
    requisitions = paths["/api/v1/technician/tickets/{ticket_number}/requisitions/"]

    assert "get" in requisitions
    assert "post" in requisitions


@pytest.mark.django_db
def test_openapi_schema_documents_requisition_review_endpoints():
    response = APIClient().get("/schema/", HTTP_ACCEPT="application/json")

    assert response.status_code == 200
    paths = response.json()["paths"]
    assert "get" in paths["/api/v1/technician/requisitions/pending/"]
    decision = paths["/api/v1/technician/requisitions/{id}/decision/"]["post"]
    assert "requestBody" in decision
    assert "200" in decision["responses"]
    assert "409" in decision["responses"]


@pytest.mark.django_db
def test_openapi_schema_documents_sla_escalation_endpoints():
    response = APIClient().get("/schema/", HTTP_ACCEPT="application/json")

    assert response.status_code == 200
    paths = response.json()["paths"]
    assert "get" in paths["/api/v1/technician/sla-escalations/"]
    acknowledge = paths[
        "/api/v1/technician/sla-escalations/{id}/acknowledge/"
    ]["post"]
    assert acknowledge["tags"] == ["SLA Escalations"]
    assert "200" in acknowledge["responses"]
    response_schema = acknowledge["responses"]["200"]["content"][
        "application/json"
    ]["schema"]
    assert response_schema["$ref"].endswith(
        "/SlaEscalationAcknowledgeResponse"
    )
    assert "404" in acknowledge["responses"]


@pytest.mark.django_db
def test_openapi_schema_documents_certificates_endpoints():
    response = APIClient().get("/schema/", HTTP_ACCEPT="application/json")

    assert response.status_code == 200

    paths = response.json()["paths"]
    certificate_paths = {
        path: operations
        for path, operations in paths.items()
        if "certificates/" in path
    }

    assert "/api/v1/certificates/" in certificate_paths
    assert "/api/v1/public/certificates/{token}/" in certificate_paths

    for path, operations in certificate_paths.items():
        for method, operation in operations.items():
            if "operationId" not in operation:
                continue
            assert operation["tags"] == ["Certificates"], (path, method)

    # The public link needs no login: anyone holding the token can read it.
    public_link = certificate_paths["/api/v1/public/certificates/{token}/"]
    assert public_link["get"].get("security", []) == []
