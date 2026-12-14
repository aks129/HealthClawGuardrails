# MCP streamable-http: stream, do not buffer; SSE-friendly
proxy_http_version 1.1;
proxy_set_header Connection "";
proxy_buffering off;
proxy_request_buffering off;
proxy_cache off;
proxy_read_timeout 300s;
proxy_send_timeout 300s;
chunked_transfer_encoding on;
# Mcp-Session-Id, X-Tenant-Id, X-Step-Up-Token, X-Purpose-Of-Use, Accept, Content-Type pass through by default
proxy_pass_header Mcp-Session-Id;
