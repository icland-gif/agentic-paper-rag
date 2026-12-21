from flask import Blueprint, jsonify, request
from ..task_queue import task_queue, TaskStatus
from .response import APIResponse, handle_api_errors

task_bp = Blueprint('tasks', __name__, url_prefix='/api/tasks')

@task_bp.route('/status/<task_id>', methods=['GET'])
@handle_api_errors
def get_task_status(task_id):
    task_status = task_queue.get_task_status(task_id)

    if not task_status:
        return APIResponse.error('任务不存在', 404)

    return APIResponse.success(task_status)

@task_bp.route('/list', methods=['GET'])
@handle_api_errors
def list_tasks():
    status_filter = request.args.get('status')

    status_enum = None
    if status_filter:
        try:
            status_enum = TaskStatus(status_filter.upper())
        except ValueError:
            pass

    tasks = task_queue.list_tasks(status_enum)

    return APIResponse.success(tasks)

@task_bp.route('/cancel/<task_id>', methods=['POST'])
@handle_api_errors
def cancel_task(task_id):
    success = task_queue.cancel_task(task_id)

    if not success:
        return APIResponse.error('取消失败，任务可能已在执行或不存在', 400)

    return APIResponse.success(message='任务已取消')

@task_bp.route('/start', methods=['POST'])
@handle_api_errors
def start_workers():
    max_workers = request.args.get('max_workers', 3, type=int)

    if task_queue._running:
        return APIResponse.success(message='任务队列已在运行')

    task_queue.start(max_workers=max_workers)

    return APIResponse.success(message=f'任务队列已启动，最大并发数: {max_workers}')

@task_bp.route('/stop', methods=['POST'])
@handle_api_errors
def stop_workers():
    if not task_queue._running:
        return APIResponse.success(message='任务队列已停止')

    task_queue.stop()

    return APIResponse.success(message='任务队列已停止')
