from flask import Flask, render_template, blueprints

main = blueprints.Blueprint('main',__name__)

@main.route('/index')
def index():
    return render_template('index.html')

# 主页路由指向index，提升可发现性
@main.route('/')
def home():
    return render_template('index.html')

# 预览统一布局与样式
@main.route('/preview')
def preview():
    return render_template('preview.html')
