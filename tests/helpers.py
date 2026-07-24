def inject_fault(client, endpoint, fault_type, params=None):
    return client.post(
        "/admin/inject-fault",
        json={"endpoint": endpoint, "fault_type": fault_type, "params": params or {}},
    )
