// 简单的toast消息函数
    function showToast(message, type = 'info') {
        // 创建toast元素
        const toast = document.createElement('div');
        toast.className = `toast show position-fixed top-5 end-5 p-3 rounded shadow-lg z-50 ${getToastClass(type)}`;
        toast.style.backgroundColor = getToastBgColor(type);
        toast.style.color = '#fff';
        toast.innerHTML = `<strong>${message}</strong>`;
        
        // 添加到body
        document.body.appendChild(toast);
        
        // 3秒后移除
        setTimeout(() => {
            toast.classList.remove('show');
            toast.classList.add('fade');
            setTimeout(() => {
                document.body.removeChild(toast);
            }, 300);
        }, 3000);
    }
    
    function getToastClass(type) {
        switch(type) {
            case 'success': return 'bg-success';
            case 'error': return 'bg-danger';
            case 'warning': return 'bg-warning';
            default: return 'bg-info';
        }
    }
    
    function getToastBgColor(type) {
        switch(type) {
            case 'success': return '#198754';
            case 'error': return '#dc3545';
            case 'warning': return '#ffc107';
            default: return '#0dcaf0';
        }
    }
    
    document.addEventListener('DOMContentLoaded', function() {
        // 初始化模态窗口
        const passwordModal = new bootstrap.Modal(document.getElementById('changePasswordModal'));
        
        // 保存个人资料
        document.getElementById('profileForm').addEventListener('submit', function(e) {
            e.preventDefault();
            
            const formData = {
                email: document.getElementById('email').value,
                full_name: document.getElementById('fullName').value,
                bio: document.getElementById('bio').value
            };
            
            fetch('/api/account/update_profile', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify(formData)
            })
            .then(response => response.json())
            .then(data => {
                if (data.success) {
                    showToast('个人资料更新成功', 'success');
                } else {
                    showToast('更新失败: ' + data.message, 'error');
                }
            })
            .catch(error => {
                showToast('更新时发生错误', 'error');
                console.error('Error:', error);
            });
        });
        
        // 修改密码相关功能
        document.getElementById('changePasswordBtn').addEventListener('click', function() {
            passwordModal.show();
        });
        
        document.getElementById('savePassword').addEventListener('click', function() {
            const currentPassword = document.getElementById('currentPassword').value;
            const newPassword = document.getElementById('newPassword').value;
            const confirmPassword = document.getElementById('confirmPassword').value;
            
            if (newPassword !== confirmPassword) {
                showToast('两次输入的新密码不一致', 'error');
                return;
            }
            
            fetch('/api/account/change_password', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json'
                },
                body: JSON.stringify({
                    current_password: currentPassword,
                    new_password: newPassword
                })
            })
            .then(response => response.json())
            .then(data => {
                if (data.success) {
                    showToast('密码修改成功', 'success');
                    passwordModal.hide();
                    document.getElementById('passwordForm').reset();
                } else {
                    showToast('修改失败: ' + data.message, 'error');
                }
            })
            .catch(error => {
                showToast('修改时发生错误', 'error');
                console.error('Error:', error);
            });
        });
        
        // 更换头像功能（占位）
        document.getElementById('changeAvatarBtn').addEventListener('click', function() {
            showToast('头像更换功能即将上线', 'info');
        });
        
        // 添加页面加载成功提示
        showToast('个人资料页面加载成功', 'success');
    });