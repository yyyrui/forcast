# 前端只有靜態檔案，直接用官方 Nginx image，把檔案和設定範本複製進去就好
FROM nginx:1.27-alpine

# API_UPSTREAM：後端位址。docker compose 裡服務名稱 api 就能解析；
#   K8s 上 Nginx 的 resolver 不會套用 search domain，要改成完整名稱，
#   例如 api.aiops.svc.cluster.local:8000（第 3 週由 ConfigMap 傳入）
# NGINX_ENTRYPOINT_LOCAL_RESOLVERS=1：讓 image 啟動時把 DNS 伺服器寫進 NGINX_LOCAL_RESOLVERS
ENV API_UPSTREAM=api:8000 \
    NGINX_ENTRYPOINT_LOCAL_RESOLVERS=1

# templates/ 底下的 *.template 會在啟動時代入環境變數，輸出到 conf.d/（取代預設站台）
COPY default.conf.template /etc/nginx/templates/default.conf.template
COPY index.html app.js /usr/share/nginx/html/

EXPOSE 80
