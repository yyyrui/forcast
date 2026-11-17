# 前端只有靜態檔案，直接用官方 Nginx image，把檔案和設定複製進去就好
FROM nginx:1.27-alpine

# 用我們的設定取代預設站台
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY index.html app.js /usr/share/nginx/html/

EXPOSE 80
